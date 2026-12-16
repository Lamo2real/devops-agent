"""slack.py: plain owner messages through Amazon Q Developer in chat applications.
Stubber checks the SNS and Chatbot requests against the real API models."""

import json

import boto3
import pytest
from botocore.stub import ANY, Stubber

from devops_agent_lambdas import slack

ENV = {"AWS_REGION": "eu-north-1", "ACCOUNT_ID": "123456789012", "NAME_PREFIX": "acme-pilot",
       "SLACK_TEAM_ID": "T0DEVTEAM1", "SLACK_ROLE_ARN": "arn:aws:iam::123456789012:role/acme-pilot-fn-slack"}
TOPIC = "arn:aws:sns:eu-north-1:123456789012:acme-pilot-slack-C0123ABCD9"


class Table:
    def __init__(self, item):
        self.item = item

    def get_item(self, Key, ConsistentRead=False):
        return {"Item": self.item} if self.item and Key == {"pk": "REPO", "sk": "orders-service"} else {}


@pytest.fixture
def env(monkeypatch):
    for k, v in {**ENV, "CREW_TABLE_NAME": "acme-pilot-crew"}.items():
        monkeypatch.setenv(k, v)


def test_three_kinds_read_plainly():
    working = slack.message(slack.WORKING, "orders-service", "the alarm went off.", ["*What happened:* x"])
    fixed = slack.message(slack.FIXED, "orders-service", "made it bigger.", ["*What we did:* y"])
    needs = slack.message(slack.NEEDS_YOU, "orders-service", "could not fix it.", ["*Why:* z"],
                          ["Free up space."], mention="U0456EFGH7", thread="alarm-1")
    assert working["version"] == "1.0" and working["source"] == "custom"
    assert working["content"]["title"] == ":mag: We're on it: orders-service"
    assert "nothing yet" in working["content"]["description"]
    assert fixed["content"]["title"].startswith(":white_check_mark: Fixed")
    assert "*What you need to do:* nothing." in fixed["content"]["description"]
    assert needs["content"]["title"].startswith(":warning: Not fixed yet")
    assert "<@U0456EFGH7>" in needs["content"]["description"] and needs["content"]["nextSteps"] == ["Free up space."]
    assert needs["metadata"]["threadId"] == "alarm-1" and needs["metadata"]["enableCustomActions"] is False
    assert "nextSteps" not in fixed["content"]


def test_a_fix_with_something_left_to_tidy_up_lists_it():
    msg = slack.message(slack.FIXED, "orders-service", "made it bigger.", ["*What we did:* y"],
                        ["Set the disk size to 150 GB in Terraform."], mention="U0456EFGH7")
    assert msg["content"]["title"].startswith(":white_check_mark: Fixed")
    assert "nothing." not in msg["content"]["description"] and "<@U0456EFGH7>" in msg["content"]["description"]
    assert msg["content"]["nextSteps"] == ["Set the disk size to 150 GB in Terraform."]


def test_limits_are_respected():
    msg = slack.message(slack.NEEDS_YOU, "r" * 300, "h", ["x" * 9000], ["s" * 500] * 20)
    assert len(msg["content"]["title"]) <= 250 and len(msg["content"]["description"]) <= 8000
    assert len(msg["content"]["nextSteps"]) == 10 and all(len(s) <= 350 for s in msg["content"]["nextSteps"])


def test_tell_owner_publishes_to_the_channels_topic(env, monkeypatch):
    sns = boto3.client("sns", region_name="eu-north-1")
    monkeypatch.setattr(slack, "_CLIENTS", {"sns": sns, "table": Table({"slackChannel": "C0123ABCD9", "slackMention": "U0456EFGH7"})})
    with Stubber(sns) as s:
        s.add_response("publish", {"MessageId": "m"}, {"TopicArn": TOPIC, "Message": ANY})
        assert slack.tell_owner("orders-service", slack.NEEDS_YOU, "h", ["w"], ["t"]) is True


def test_message_body_is_the_custom_notification_json(env, monkeypatch):
    published = []

    class Sns:
        def publish(self, **kw):
            published.append(kw)
    monkeypatch.setattr(slack, "_CLIENTS", {"sns": Sns(), "table": Table({"slackChannel": "C0123ABCD9", "slackMention": "U0456EFGH7"})})
    slack.tell_owner("orders-service", slack.NEEDS_YOU, "h", ["w"], ["t"], thread="alarm-9")
    body = json.loads(published[0]["Message"])
    assert body["content"]["textType"] == "client-markdown" and body["metadata"]["threadId"] == "alarm-9"


@pytest.mark.parametrize("item", [None, {}, {"slackChannel": ""}, {"slackChannel": "not-an-id"}])
def test_no_owner_means_no_message(env, monkeypatch, item):
    monkeypatch.setattr(slack, "_CLIENTS", {"table": Table(item)})
    assert slack.tell_owner("orders-service", slack.FIXED, "h", ["w"]) is False


def test_a_broken_slack_never_breaks_the_caller(env, monkeypatch):
    class Boom:
        def publish(self, **kw):
            raise RuntimeError("SNS down")
    monkeypatch.setattr(slack, "_CLIENTS", {"sns": Boom(), "table": Table({"slackChannel": "C0123ABCD9"})})
    assert slack.tell_owner("orders-service", slack.FIXED, "h", ["w"]) is False


def test_plain_reason_reads_the_numbers():
    data = json.dumps({"recentDatapoints": [85.25], "threshold": 80.0})
    assert slack.plain_reason("Threshold Crossed", data, "disk_used_percent") == "disk_used_percent is 85.25, past the limit of 80."
    assert slack.plain_reason("Threshold Crossed: 3 datapoints", "") == "Threshold Crossed: 3 datapoints"


def test_one_thread_per_time_an_alarm_goes_off():
    t = slack.thread_for("eu-north-1", "1", "a", "2026-12-10T11:59:00Z")
    assert t == slack.thread_for("eu-north-1", "1", "a", "2026-12-10T11:59:00Z")
    assert t != slack.thread_for("eu-north-1", "1", "b", "2026-12-10T11:59:00Z")
    assert t != slack.thread_for("eu-north-1", "1", "a", "2026-12-11T08:00:00Z")


def test_test_message_does_not_say_fixed():
    msg = slack.test_message("orders-service", {"mention": ""})
    assert msg["content"]["title"] == ":bell: Test message: orders-service"


# --- channel setup (crew app) ---------------------------------------------------------------

@pytest.fixture
def setup_clients(monkeypatch):
    sns = boto3.client("sns", region_name="eu-north-1")
    chatbot = boto3.client("chatbot", region_name="us-east-2")
    monkeypatch.setattr(slack, "_CLIENTS", {"sns": sns, "chatbot": chatbot})
    with Stubber(sns) as s1, Stubber(chatbot) as s2:
        s1.add_response("create_topic", {"TopicArn": TOPIC}, {
            "Name": "acme-pilot-slack-C0123ABCD9", "Tags": [{"Key": "devops-agent-crew", "Value": "acme-pilot"}]})
        yield s2
        s1.assert_no_pending_responses()
        s2.assert_no_pending_responses()


def test_new_channel_gets_a_topic_and_an_amazon_q_configuration(setup_clients):
    setup_clients.add_response("describe_slack_channel_configurations", {"SlackChannelConfigurations": []}, {})
    setup_clients.add_response("create_slack_channel_configuration", {}, {
        "SlackTeamId": "T0DEVTEAM1", "SlackChannelId": "C0123ABCD9", "ConfigurationName": "acme-pilot-C0123ABCD9",
        "IamRoleArn": ENV["SLACK_ROLE_ARN"], "SnsTopicArns": [TOPIC], "LoggingLevel": "ERROR",
        "Tags": [{"TagKey": "devops-agent-crew", "TagValue": "acme-pilot"}]})
    assert slack.ensure_channel("C0123ABCD9", ENV) == TOPIC


def test_existing_channel_configuration_is_reused(setup_clients):
    cfg = {"SlackTeamName": "Acme", "SlackTeamId": "T0DEVTEAM1", "SlackChannelId": "C0123ABCD9", "SlackChannelName": "ops",
           "ChatConfigurationArn": "arn:aws:chatbot::123456789012:chat-configuration/slack-channel/acme-pilot-C0123ABCD9",
           "IamRoleArn": ENV["SLACK_ROLE_ARN"], "SnsTopicArns": [TOPIC], "ConfigurationName": "acme-pilot-C0123ABCD9"}
    setup_clients.add_response("describe_slack_channel_configurations", {"SlackChannelConfigurations": [cfg]}, {})
    assert slack.ensure_channel("C0123ABCD9", ENV) == TOPIC  # no update: already subscribed


def test_setup_failure_explains_what_to_check(setup_clients):
    setup_clients.add_response("describe_slack_channel_configurations", {"SlackChannelConfigurations": []}, {})
    setup_clients.add_client_error("create_slack_channel_configuration", "InvalidRequestException", "workspace not authorized")
    with pytest.raises(slack.SlackSetupError, match="connected the workspace to Amazon Q"):
        slack.ensure_channel("C0123ABCD9", ENV)


def test_setup_errors_leave_aws_codes_out_of_the_message(setup_clients):
    setup_clients.add_response("describe_slack_channel_configurations", {"SlackChannelConfigurations": []}, {})
    setup_clients.add_client_error("create_slack_channel_configuration", "InvalidRequestException", "workspace not authorized")
    with pytest.raises(slack.SlackSetupError) as exc:
        slack.ensure_channel("C0123ABCD9", ENV)
    assert "InvalidRequestException" not in str(exc.value) and "not authorized" not in str(exc.value)


def test_no_workspace_id_means_slack_is_not_connected():
    with pytest.raises(slack.SlackSetupError, match="not connected to this crew room yet"):
        slack.ensure_channel("C0123ABCD9", {**ENV, "SLACK_TEAM_ID": ""})


def test_missing_bootstrap_rights_are_explained(monkeypatch):
    sns = boto3.client("sns", region_name="eu-north-1")
    monkeypatch.setattr(slack, "_CLIENTS", {"sns": sns})
    with Stubber(sns) as s:
        s.add_client_error("create_topic", "AuthorizationError", "not allowed")
        with pytest.raises(slack.SlackSetupError, match="not allowed to set up Slack yet"):
            slack.ensure_channel("C0123ABCD9", ENV)


@pytest.mark.parametrize("data", ["[1, 2]", '{"recentDatapoints": "x", "threshold": 80}', '{"recentDatapoints": [null], "threshold": 80}', "not json"])
def test_odd_reason_data_falls_back_to_the_reason(data):
    assert slack.plain_reason("Threshold Crossed", data) == "Threshold Crossed"
