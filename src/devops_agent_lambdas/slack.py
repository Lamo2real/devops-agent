"""Tell a repository's owner in Slack what happened, in plain words.

Each repository on the crew board can have an owner: a Slack channel, and
optionally one person to @mention. Messages go through Amazon Q Developer in
chat applications (formerly AWS Chatbot): the project publishes a "custom
notification" to an SNS topic per Slack channel, and Amazon Q posts it. No Slack
token is stored anywhere.

Every message says at a glance which kind it is (HEADS):

    WORKING     something went wrong, the agent is on it, nothing to do yet
    FIXED       what was wrong and what was done; anything left to tidy up
    NEEDS_YOU   what is wrong, why it was not fixed, and what to do now
    PR_READY    a fix is ready as a pull request; check and merge it
    TEST        the crew room's test message for a new owner channel

One-time setup by the customer's Slack admin (docs/ONBOARDING.md): authorize the
Slack workspace in Amazon Q Developer in chat applications, and /invite
@Amazon Q in each owner channel.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

LOG = logging.getLogger(__name__)

CHANNEL_ID = re.compile(r"^[CG][A-Z0-9]{8,12}$")  # public C…, private G… (older)
USER_ID = re.compile(r"^[UW][A-Z0-9]{8,12}$")
TEAM_ID = re.compile(r"^T[A-Z0-9]{8,12}$")
CHATBOT_REGION = "us-east-2"  # the Amazon Q Developer in chat applications API is served here

WORKING, FIXED, NEEDS_YOU, TEST, PR_READY = "working", "fixed", "needs_you", "test", "pr_ready"
HEADS = {
    WORKING: (":mag:", "We're on it"),
    FIXED: (":white_check_mark:", "Fixed"),
    NEEDS_YOU: (":warning:", "Not fixed yet: you need to act"),
    TEST: (":bell:", "Test message"),
    PR_READY: (":hammer_and_wrench:", "Fix ready: please check it"),
}

_CLIENTS: dict[str, Any] = {}


def client(name: str) -> Any:
    if name not in _CLIENTS:
        cfg = Config(retries={"mode": "standard", "max_attempts": 5}, connect_timeout=5, read_timeout=20)
        if name == "table":
            _CLIENTS[name] = boto3.resource("dynamodb").Table(os.environ["CREW_TABLE_NAME"])
        elif name == "chatbot":
            _CLIENTS[name] = boto3.client("chatbot", region_name=CHATBOT_REGION, config=cfg)
        else:
            _CLIENTS[name] = boto3.client(name, config=cfg)
    return _CLIENTS[name]


# --- where a channel's messages go ----------------------------------------------------

def topic_name(prefix: str, channel: str) -> str:
    return f"{prefix}-slack-{channel}"[:256]


def topic_arn(channel: str, env: dict[str, str] | None = None) -> str:
    env = env if env is not None else dict(os.environ)
    partition = env.get("AWS_PARTITION", "aws")
    return f"arn:{partition}:sns:{env['AWS_REGION']}:{env['ACCOUNT_ID']}:{topic_name(env['NAME_PREFIX'], channel)}"


def owner_of(repo: str) -> dict[str, str] | None:
    """The repository's Slack owner from the crew board, or None."""
    if not os.environ.get("CREW_TABLE_NAME") or not repo:
        return None
    item = client("table").get_item(Key={"pk": "REPO", "sk": repo}, ConsistentRead=True).get("Item") or {}
    channel = str(item.get("slackChannel") or "")
    if not CHANNEL_ID.match(channel):
        return None
    mention = str(item.get("slackMention") or "")
    return {"channel": channel, "mention": mention if USER_ID.match(mention) else ""}


# --- the message ------------------------------------------------------------------------

def thread_for(region: str, account: str, alarm_name: str, since: str) -> str:
    """One thread per time an alarm goes off ('since' is CloudWatch's state timestamp,
    the same in every rule's copy of the event): 'we're on it' and 'fixed' read as one story."""
    return "alarm-" + hashlib.sha256(f"{region}|{account}|{alarm_name}|{since}".encode()).hexdigest()[:32]


def plain_reason(reason: str, reason_data: str = "", metric: str = "") -> str:
    """'disk_used_percent is 85.3, over the limit of 80' from CloudWatch's state reason."""
    try:
        data = json.loads(reason_data) if reason_data else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    points, limit = data.get("recentDatapoints") or [], data.get("threshold")
    if isinstance(points, list) and points and isinstance(points[-1], (int, float)) and isinstance(limit, (int, float)):
        value = points[-1]
        what = metric or "the measured value"
        return f"{what} is {value:g}, past the limit of {float(limit):g}."
    return reason or "the alarm went off."


def message(kind: str, repo: str, headline: str, what: list[str], todo: list[str] | None = None,
            mention: str = "", thread: str = "", waiting: str = "") -> dict[str, Any]:
    """A custom notification in Amazon Q's format. `what` explains, `todo` lists the
    steps the owner must take: always for NEEDS_YOU and PR_READY, and for FIXED when
    something is left to tidy up (for the rest it says there is nothing to do)."""
    emoji, label = HEADS[kind]
    lines = [f"*{label}* on *{repo}*: {headline}", ""]
    lines += what
    lines.append("")
    asks = kind in (NEEDS_YOU, PR_READY) or (kind == FIXED and bool(todo))
    if asks:
        lines.append("*What you need to do:*" + (f" <@{mention}>" if mention else ""))
    elif kind == WORKING:
        lines.append("*What you need to do:* nothing yet." + (f" {waiting}" if waiting else ""))
    else:
        lines.append("*What you need to do:* nothing.")
    content: dict[str, Any] = {
        "textType": "client-markdown",
        "title": f"{emoji} {label}: {repo}"[:250],
        "description": "\n".join(lines)[:8000],
    }
    if asks:
        content["nextSteps"] = [step[:350] for step in (todo or ["Look at it and decide what to do."])][:10]
    msg: dict[str, Any] = {"version": "1.0", "source": "custom", "content": content,
                           "metadata": {"enableCustomActions": False, "summary": f"{label}: {repo}"[:250]}}
    if thread:
        msg["metadata"]["threadId"] = thread[:200]
    return msg


def tell_owner(repo: str, kind: str, headline: str, what: list[str], todo: list[str] | None = None,
               thread: str = "", waiting: str = "") -> bool:
    """Post to the repository's owner channel. False when it has no owner in Slack.
    Never raises: a message that cannot be sent must not stop the fix itself."""
    try:
        owner = owner_of(repo)
        if not owner:
            LOG.info("no Slack owner for %s; message not sent", repo)
            return False
        body = message(kind, repo, headline, what, todo, owner["mention"], thread, waiting)
        client("sns").publish(TopicArn=topic_arn(owner["channel"]), Message=json.dumps(body))
        return True
    except Exception:  # noqa: BLE001 - logged only; Slack is a courtesy and must not stop the fix
        LOG.exception("could not tell the owner of %s in Slack", repo)
        return False


# --- setting a channel up (crew app) --------------------------------------------------------

class SlackSetupError(Exception):
    """Why a channel could not be set up, in words the crew room shows as they are."""


def ensure_channel(channel: str, env: dict[str, str] | None = None) -> str:
    """Make sure messages for this Slack channel reach it: an SNS topic and an
    Amazon Q channel configuration subscribed to it. Idempotent. Returns the topic."""
    env = env if env is not None else dict(os.environ)
    team = env.get("SLACK_TEAM_ID", "")
    if not TEAM_ID.match(team):
        raise SlackSetupError("Slack is not connected to this crew room yet. "
                              "Ask whoever set up the crew room to connect your Slack workspace.")
    prefix = env["NAME_PREFIX"]
    name = f"{prefix}-{channel}"[:128]
    try:
        arn = client("sns").create_topic(
            Name=topic_name(prefix, channel), Tags=[{"Key": "devops-agent-crew", "Value": prefix}])["TopicArn"]
        chatbot = client("chatbot")
        existing = None
        kwargs: dict[str, Any] = {}
        while True:
            page = chatbot.describe_slack_channel_configurations(**kwargs)
            existing = next((c for c in page.get("SlackChannelConfigurations", [])
                             if c.get("ConfigurationName") == name), None)
            if existing or not page.get("NextToken"):
                break
            kwargs["NextToken"] = page["NextToken"]
        if existing:
            if arn not in existing.get("SnsTopicArns", []):
                chatbot.update_slack_channel_configuration(
                    ChatConfigurationArn=existing["ChatConfigurationArn"], SlackChannelId=channel,
                    SnsTopicArns=sorted(set(existing.get("SnsTopicArns", [])) | {arn}))
        else:
            chatbot.create_slack_channel_configuration(
                SlackTeamId=team, SlackChannelId=channel, ConfigurationName=name, IamRoleArn=env["SLACK_ROLE_ARN"],
                SnsTopicArns=[arn], LoggingLevel="ERROR", Tags=[{"TagKey": "devops-agent-crew", "TagValue": prefix}])
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        LOG.warning("could not set up Slack channel %s", channel, exc_info=True)
        if "AccessDenied" in code or "Authoriz" in code:
            raise SlackSetupError("This crew room is not allowed to set up Slack yet. "
                                  "Ask your AWS administrator to update its permissions.") from exc
        raise SlackSetupError("Slack could not be set up for this channel. Check that your Slack admin connected "
                              "the workspace to Amazon Q and that @Amazon Q was invited to the channel, "
                              "then try again.") from exc
    except BotoCoreError as exc:
        LOG.warning("could not reach AWS to set up Slack channel %s", channel, exc_info=True)
        raise SlackSetupError("Slack could not be set up for this channel right now. Try again in a minute.") from exc
    return arn


def test_message(repo: str, owner: dict[str, str]) -> dict[str, Any]:
    return message(TEST, repo, "this is a test message from the crew room.", [
        "If you can read this, this channel will hear about every problem on this repository: "
        "when an agent starts working on it, when it is fixed, and when you need to act."],
        mention=owner.get("mention", ""))
