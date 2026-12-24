"""Tell a repository's owner in Slack what happened, in plain words.

Each repository on the crew board can have an owner: a Slack channel, and
optionally one person to @mention. Messages go through Amazon Q Developer in
chat applications (formerly AWS Chatbot): the project publishes a "custom
notification" to an SNS topic per Slack channel, and Amazon Q posts it. No Slack
token is stored anywhere.

What a message says and which kind it is comes from notify.py; this module gives it Slack's form.

One-time setup by the customer's Slack admin (docs/ONBOARDING.md): authorize the
Slack workspace in Amazon Q Developer in chat applications, and /invite
@Amazon Q in each owner channel.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import notify

LOG = logging.getLogger(__name__)

CHANNEL_ID = re.compile(r"^[CG][A-Z0-9]{8,12}$")  # public C…, private G… (older)
USER_ID = re.compile(r"^[UW][A-Z0-9]{8,12}$")
TEAM_ID = re.compile(r"^T[A-Z0-9]{8,12}$")
# A channel as people copy it. The desktop app, the browser and "Copy link" each write another address.
_CLIENT_LINK = re.compile(r"https://app\.slack\.com/client/([TE][A-Z0-9]{8,12})/([CGD][A-Z0-9]{8,12})(?:[/?#]\S*)?")
_ARCHIVE_LINK = re.compile(r"https://[a-z0-9-]+(?:\.enterprise)?\.slack\.com/archives/([CGD][A-Z0-9]{8,12})(?:[/?#]\S*)?")
_BARE = re.compile(r"[CGD][A-Z0-9]{8,12}")
CHATBOT_REGION = "us-east-2"  # the Amazon Q Developer in chat applications API is served here

_CLIENTS: dict[str, Any] = {}


def client(name: str) -> Any:
    if name not in _CLIENTS:
        cfg = Config(retries={"mode": "standard", "max_attempts": 5}, connect_timeout=5, read_timeout=20)
        if name == "chatbot":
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


# --- the message ------------------------------------------------------------------------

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


EMOJI = {notify.WORKING: ":mag:", notify.FIXED: ":white_check_mark:", notify.SETTLED: ":white_check_mark:", notify.NEEDS_YOU: ":warning:",
         notify.PR_READY: ":hammer_and_wrench:", notify.TEST: ":bell:", notify.UPDATE: ":information_source:", notify.NOT_STARTED: ":hourglass:"}


def reason_of(alarm: dict[str, Any]) -> str:
    """plain_reason() of the alarm on a case."""
    metric = next((((m.get("metricStat") or {}).get("metric") or {}).get("name", "") for m in alarm.get("metrics") or []), "")
    return plain_reason(alarm.get("reason") or "", alarm.get("reason_data") or "", metric)


def escape(text: Any) -> str:
    """Text for Slack: no mentions, no <!channel>, no disguised links. Slack has no way to escape its
    bold and code marks; they change how a word looks and nothing else."""
    text = str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"@(?=(?:channel|here|everyone)\b)", "@\u200b", text)


def render(note: dict[str, Any], case: dict[str, Any], mention: str = "") -> dict[str, Any]:
    """The note as a custom notification of Amazon Q, in one Slack thread per case. Amazon Q shows
    nextSteps as a list below the description, so the description ends with their heading.
    Slack tells nobody about a reply in a thread unless it mentions them. So a message that asks someone
    to act, with nobody to mention, goes in the channel itself, where people see it."""
    head, act = notify.heading(note), notify.asks(note)
    headline = notify.headline(case, note)
    steps: list[str] = []
    for found, rest in notify.CUTS:
        blocks = ["\n".join(t for t in (f"*{escape(headline)}*", escape(notify.about(case))) if t)]
        for part, heading, value in notify.sections(case, note, found, rest):
            if isinstance(value, list):
                steps = [notify.fit(step, 350, escape) for step in value][:10]
            else:
                blocks.append(f"*{heading}*\n{escape(value)}")
        links = notify.links_of(case, note)
        if links:
            blocks.append("*Links*\n" + " | ".join(f"<{escape(url)}|{escape(label)}>" for label, url in links))
        blocks.append(f"_{escape(notify.last_line(note))}_")
        if steps:
            blocks.append("*What you need to do*" + (f" <@{mention}>" if mention and act else ""))
        description = "\n\n".join(blocks)
        if len(description) <= 8000:
            break
    content: dict[str, Any] = {
        "textType": "client-markdown",
        "title": notify.fit(f"{EMOJI[notify.look(note)]} {head}" + (f" - {case['repo']}" if case.get("repo") else ""), 250, escape),
        "description": description,
    }
    if steps:
        content["nextSteps"] = steps
    metadata: dict[str, Any] = {"enableCustomActions": False, "summary": notify.fit(notify.summary(case, note, f"{head}: {headline}"), 250, escape)}
    if case.get("sk") and (mention or not act):
        metadata["threadId"] = case["sk"]
    return {"version": "1.0", "source": "custom", "content": content, "metadata": metadata}


def publish(channel: str, body: dict[str, Any]) -> None:
    """Hand the notification to Amazon Q. Raises when AWS does not take it."""
    client("sns").publish(TopicArn=topic_arn(channel), Message=json.dumps(body))


# --- setting a channel up (crew app) --------------------------------------------------------

class NotAnAddress(ValueError):
    """What was pasted is not a channel, in words the crew room shows as they are."""


def parse_address(text: str) -> dict[str, str]:
    """{channel, team} from a pasted Slack link or a bare channel ID. team is "" when the text does not name
    the workspace. web/rules.js slackAddress() reads the same, and tests give both the same cases."""
    text = str(text or "").strip()
    team, channel = "", ""
    link = _CLIENT_LINK.fullmatch(text)
    if link:
        team, channel = link[1] if link[1].startswith("T") else "", link[2]  # E...: an Enterprise organization
    elif (archive := _ARCHIVE_LINK.fullmatch(text)):
        channel = archive[1]
    elif _BARE.fullmatch(text.upper()):
        channel = text.upper()
    if channel.startswith("D"):
        raise NotAnAddress("This is a direct message. Open a channel.")
    if not channel:
        raise NotAnAddress("This is not a Slack channel. Copy the channel's link in Slack and paste it here.")
    return {"channel": channel, "team": team}


class SlackSetupError(Exception):
    """Why a channel could not be set up, in words the crew room shows as they are."""


def ensure_channel(channel: str, team_id: str, env: dict[str, str] | None = None) -> str:
    """Make sure messages for this Slack channel of this workspace reach it: an SNS topic and an
    Amazon Q channel configuration subscribed to it. Idempotent. Returns the topic."""
    env = env if env is not None else dict(os.environ)
    if not TEAM_ID.match(team_id):
        raise SlackSetupError("We need the workspace ID of your Slack. It starts with T.")
    prefix = env["NAME_PREFIX"]
    name = f"{prefix}-{channel}"[:128]
    # AWS cannot move a configuration to another workspace, so the right one gets a name of its own when the
    # first name is taken by a wrong workspace.
    other_name = f"{prefix}-{channel}-{team_id}"[:128]
    try:
        arn = client("sns").create_topic(
            Name=topic_name(prefix, channel), Tags=[{"Key": "devops-agent-crew", "Value": prefix}])["TopicArn"]
        chatbot = client("chatbot")
        existing, taken = None, False
        kwargs: dict[str, Any] = {}
        while True:
            page = chatbot.describe_slack_channel_configurations(**kwargs)
            for c in page.get("SlackChannelConfigurations", []):
                if c.get("ConfigurationName") in (name, other_name):
                    if c.get("SlackTeamId") == team_id:
                        existing = existing or c
                    else:
                        taken = True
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
                SlackTeamId=team_id, SlackChannelId=channel, ConfigurationName=other_name if taken else name, IamRoleArn=env["SLACK_ROLE_ARN"],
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

