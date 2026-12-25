"""slack.py: plain owner messages through Amazon Q Developer in chat applications.
Stubber checks the SNS and Chatbot requests against the real API models."""

import json

import boto3
import pytest
from botocore.stub import ANY, Stubber

from devops_agent_lambdas import notify, slack

ENV = {"AWS_REGION": "eu-north-1", "ACCOUNT_ID": "123456789012", "NAME_PREFIX": "acme-pilot",
       "SLACK_TEAM_ID": "T0DEVTEAM1", "SLACK_ROLE_ARN": "arn:aws:iam::123456789012:role/acme-pilot-fn-slack"}
TOPIC = "arn:aws:sns:eu-north-1:123456789012:acme-pilot-slack-C0123ABCD9"


@pytest.fixture
def env(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)


def test_plain_reason_reads_the_numbers():
    data = json.dumps({"recentDatapoints": [85.25], "threshold": 80.0})
    assert slack.plain_reason("Threshold Crossed", data, "disk_used_percent") == "disk_used_percent is 85.25, past the limit of 80."
    assert slack.plain_reason("Threshold Crossed: 3 datapoints", "") == "Threshold Crossed: 3 datapoints"


# --- a note about a case --------------------------------------------------------------------------

CASE = {"sk": "20261223T030000Z-a-0123456789ab", "source": "alarm", "title": "orders-disk", "repo": "orders-service", "firedCount": 1,
        "found": "x", "links": {"alarm": "https://alarm.example/?a=1&b=2", "investigation": "https://agent.example/2"}}


def test_the_whole_notification():
    note = notify.note("hand-over", notify.NEEDS_YOU, "The disk is almost full.", happened="It is 91 % full.", found="Old logs fill it.",
                       did="Nothing was changed.", why="The agent may not change this.", todo=["Delete old logs.", "Turn on log rotation."])
    assert slack.render(note, CASE, "U0456EFGH7") == {
        "version": "1.0", "source": "custom", "content": {
            "textType": "client-markdown",
            "title": ":warning: Not fixed yet: you need to act - orders-service",
            "description": """*The disk is almost full.*
orders-service | Alarm orders-disk | went off 23 Dec 2026, 03:00 UTC

*What happened*
It is 91 % full.

*What the agent found*
Old logs fill it.

*What we did*
Nothing was changed.

*Why it was not fixed*
The agent may not change this.

*Links*
<https://agent.example/2|Investigation> | <https://alarm.example/?a=1&amp;b=2|Alarm>

_Written with an AI agent. Check before you act._

*What you need to do* <@U0456EFGH7>""",
            "nextSteps": ["Delete old logs.", "Turn on log rotation."]},
        "metadata": {"enableCustomActions": False, "threadId": CASE["sk"],
                     "summary": "You need to act: orders-disk (orders-service)"}}


@pytest.mark.parametrize("kind", list(notify.HEADS))
def test_a_person_is_only_mentioned_when_they_have_to_act(kind):
    body = slack.render(notify.note("k", kind, "h", todo=["Do it."]), CASE, "U0456EFGH7")
    assert ("<@U0456EFGH7>" in body["content"]["description"]) is (kind in notify.ASKS)
    assert notify.HEADS[kind] in body["content"]["title"] and body["content"]["nextSteps"] == ["Do it."]


@pytest.mark.parametrize("kind, mention, threaded", [
    (notify.WORKING, "", True), (notify.UPDATE, "", True), (notify.NEEDS_YOU, "", False), (notify.PR_READY, "", False),
    (notify.NEEDS_YOU, "U0456EFGH7", True)])
def test_a_call_to_act_is_never_a_silent_reply_in_a_thread(kind, mention, threaded):
    metadata = slack.render(notify.note("k", kind, "h"), CASE, mention)["metadata"]
    assert metadata.get("threadId") == (CASE["sk"] if threaded else None)


def test_a_quiet_message_says_that_there_is_nothing_to_do():
    content = slack.render(notify.note("working", notify.WORKING, "h", waiting="You hear from us in two hours at most."), CASE)["content"]
    assert "*What you need to do*\nNothing yet." in content["description"] and "nextSteps" not in content
    assert "*What happens next*\nYou hear from us" in content["description"]


def test_a_test_message_without_a_case():
    body = slack.render(notify.note("test", notify.TEST, "This is a test."), {})
    assert body["content"]["title"] == ":bell: Test message" and "threadId" not in body["metadata"]
    assert "Links" not in body["content"]["description"]


def test_text_of_others_cannot_mention_or_link():
    evil = "<!channel> @channel @here <@U0AAAAAAA1> <http://evil.example|Pull request> &"
    note = notify.note("k", notify.NEEDS_YOU, evil, happened=evil, found=evil, did=evil, why=evil, todo=[evil], waiting=evil)
    case = {**CASE, "title": evil, "links": {"pr": "http://evil.example", "ticket": "https://x.example/|<!channel>"}}
    text = json.dumps(slack.render(note, case), ensure_ascii=False)
    for bad in ("<", "@channel", "@here"):
        assert bad not in text


@pytest.mark.parametrize("char", ["x", "&", "\u6771"])
def test_amazon_q_limits_hold_and_nothing_is_cut_in_half(char):
    note = notify.note("k", notify.NEEDS_YOU, char * 400, happened=char * 2000, found=char * 2000, did=char * 2000, why=char * 900,
                       todo=[char * 500] * 12, waiting=char * 400)
    body = slack.render(note, {**CASE, "title": char * 400, "repo": "r" * 100}, "U0456EFGH7")
    content = body["content"]
    assert len(content["title"]) <= 250 and len(body["metadata"]["summary"]) <= 250 and len(content["description"]) <= 8000
    assert len(content["nextSteps"]) == 10 and all(len(s) <= 350 for s in content["nextSteps"])
    assert content["description"].endswith("<@U0456EFGH7>") and "|Alarm>" in content["description"]
    for text in (body["metadata"]["summary"], *content["nextSteps"]):
        assert "&" not in text.replace("&amp;", "")


def test_publish_raises(env, monkeypatch):
    sns = boto3.client("sns", region_name="eu-north-1")
    monkeypatch.setattr(slack, "_CLIENTS", {"sns": sns})
    with Stubber(sns) as s:
        s.add_response("publish", {"MessageId": "m"}, {"TopicArn": TOPIC, "Message": '{"a": 1}'})
        assert slack.publish("C0123ABCD9", {"a": 1}) is None
        s.add_client_error("publish", "NotFound", "no topic")
        with pytest.raises(sns.exceptions.ClientError):
            slack.publish("C0123ABCD9", {"a": 1})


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
    assert slack.ensure_channel("C0123ABCD9", "T0DEVTEAM1", ENV) == TOPIC


def test_existing_channel_configuration_is_reused(setup_clients):
    cfg = {"SlackTeamName": "Acme", "SlackTeamId": "T0DEVTEAM1", "SlackChannelId": "C0123ABCD9", "SlackChannelName": "ops",
           "ChatConfigurationArn": "arn:aws:chatbot::123456789012:chat-configuration/slack-channel/acme-pilot-C0123ABCD9",
           "IamRoleArn": ENV["SLACK_ROLE_ARN"], "SnsTopicArns": [TOPIC], "ConfigurationName": "acme-pilot-C0123ABCD9"}
    setup_clients.add_response("describe_slack_channel_configurations", {"SlackChannelConfigurations": [cfg]}, {})
    assert slack.ensure_channel("C0123ABCD9", "T0DEVTEAM1", ENV) == TOPIC  # no update: already subscribed


def test_a_configuration_of_a_wrong_workspace_is_not_reused(setup_clients):
    cfg = {"SlackTeamName": "Other", "SlackTeamId": "T0WRONGONE", "SlackChannelId": "C0123ABCD9", "SlackChannelName": "ops",
           "ChatConfigurationArn": "arn:aws:chatbot::123456789012:chat-configuration/slack-channel/acme-pilot-C0123ABCD9",
           "IamRoleArn": ENV["SLACK_ROLE_ARN"], "SnsTopicArns": [TOPIC], "ConfigurationName": "acme-pilot-C0123ABCD9"}
    setup_clients.add_response("describe_slack_channel_configurations", {"SlackChannelConfigurations": [cfg]}, {})
    setup_clients.add_response("create_slack_channel_configuration", {}, {
        "SlackTeamId": "T0NEWTEAM1", "SlackChannelId": "C0123ABCD9", "ConfigurationName": "acme-pilot-C0123ABCD9-T0NEWTEAM1",
        "IamRoleArn": ENV["SLACK_ROLE_ARN"], "SnsTopicArns": [TOPIC], "LoggingLevel": "ERROR",
        "Tags": [{"TagKey": "devops-agent-crew", "TagValue": "acme-pilot"}]})
    assert slack.ensure_channel("C0123ABCD9", "T0NEWTEAM1", ENV) == TOPIC


def test_the_configuration_of_the_right_workspace_is_found_behind_a_wrong_one(setup_clients):
    wrong, right = ({"SlackTeamName": "x", "SlackTeamId": team, "SlackChannelId": "C0123ABCD9", "SlackChannelName": "ops",
                     "ChatConfigurationArn": f"arn:aws:chatbot::123456789012:chat-configuration/slack-channel/{name}",
                     "IamRoleArn": ENV["SLACK_ROLE_ARN"], "SnsTopicArns": [TOPIC], "ConfigurationName": name}
                    for team, name in (("T0WRONGONE", "acme-pilot-C0123ABCD9"), ("T0NEWTEAM1", "acme-pilot-C0123ABCD9-T0NEWTEAM1")))
    setup_clients.add_response("describe_slack_channel_configurations", {"SlackChannelConfigurations": [wrong], "NextToken": "2"}, {})
    setup_clients.add_response("describe_slack_channel_configurations", {"SlackChannelConfigurations": [right]}, {"NextToken": "2"})
    assert slack.ensure_channel("C0123ABCD9", "T0NEWTEAM1", ENV) == TOPIC


def test_setup_failure_explains_what_to_check(setup_clients):
    setup_clients.add_response("describe_slack_channel_configurations", {"SlackChannelConfigurations": []}, {})
    setup_clients.add_client_error("create_slack_channel_configuration", "InvalidRequestException", "workspace not authorized")
    with pytest.raises(slack.SlackSetupError, match="connected the workspace to Amazon Q"):
        slack.ensure_channel("C0123ABCD9", "T0DEVTEAM1", ENV)


def test_setup_errors_leave_aws_codes_out_of_the_message(setup_clients):
    setup_clients.add_response("describe_slack_channel_configurations", {"SlackChannelConfigurations": []}, {})
    setup_clients.add_client_error("create_slack_channel_configuration", "InvalidRequestException", "workspace not authorized")
    with pytest.raises(slack.SlackSetupError) as exc:
        slack.ensure_channel("C0123ABCD9", "T0DEVTEAM1", ENV)
    assert "InvalidRequestException" not in str(exc.value) and "not authorized" not in str(exc.value)


def test_without_a_workspace_id_nothing_is_set_up():
    with pytest.raises(slack.SlackSetupError, match="workspace ID"):
        slack.ensure_channel("C0123ABCD9", "", ENV)


# The browser reads the same (tests/test_crew_web.py gives these to slackAddress() in web/rules.js).
ADDRESSES = [
    ("https://app.slack.com/client/T0123ABCD9/C0456EFGH1", ("C0456EFGH1", "T0123ABCD9")),
    ("https://app.slack.com/client/T0123ABCD9/G0456EFGH1/thread/C0456EFGH1-1700000000.000100", ("G0456EFGH1", "T0123ABCD9")),
    ("https://app.slack.com/client/E0123ABCD9/C0456EFGH1", ("C0456EFGH1", "")),
    ("https://acme.slack.com/archives/C0456EFGH1", ("C0456EFGH1", "")),
    ("https://acme.enterprise.slack.com/archives/C0456EFGH1", ("C0456EFGH1", "")),
    ("https://acme.slack.com/archives/C0456EFGH1/p1700000000000100?thread_ts=1700000000.000100&cid=C0456EFGH1", ("C0456EFGH1", "")),
    ("  C0456EFGH1 ", ("C0456EFGH1", "")),
    ("g0456efgh1", ("G0456EFGH1", "")),
]
REFUSED = [
    ("https://app.slack.com/client/T0123ABCD9/D0456EFGH1", "direct message"),
    ("https://acme.slack.com/archives/D0456EFGH1", "direct message"),
    ("D0456EFGH1", "direct message"),
    ("https://app.slack.com/client/T0123ABCD9", "not a Slack channel"),
    ("https://acme.slack.com.evil.example/archives/C0456EFGH1", "not a Slack channel"),
    ("http://acme.slack.com/archives/C0456EFGH1", "not a Slack channel"),
    ("https://example.com/?u=https://acme.slack.com/archives/C0456EFGH1", "not a Slack channel"),
    ("#ops", "not a Slack channel"), ("", "not a Slack channel"),
]


@pytest.mark.parametrize("text,found", ADDRESSES)
def test_every_link_slack_gives_is_read(text, found):
    assert slack.parse_address(text) == dict(zip(("channel", "team"), found))


@pytest.mark.parametrize("text,why", REFUSED)
def test_what_is_not_a_channel_is_refused_in_plain_words(text, why):
    with pytest.raises(slack.NotAnAddress, match=why):
        slack.parse_address(text)


def test_missing_bootstrap_rights_are_explained(monkeypatch):
    sns = boto3.client("sns", region_name="eu-north-1")
    monkeypatch.setattr(slack, "_CLIENTS", {"sns": sns})
    with Stubber(sns) as s:
        s.add_client_error("create_topic", "AuthorizationError", "not allowed")
        with pytest.raises(slack.SlackSetupError, match="not allowed to set up Slack yet"):
            slack.ensure_channel("C0123ABCD9", "T0DEVTEAM1", ENV)


@pytest.mark.parametrize("data", ["[1, 2]", '{"recentDatapoints": "x", "threshold": 80}', '{"recentDatapoints": [null], "threshold": 80}', "not json"])
def test_odd_reason_data_falls_back_to_the_reason(data):
    assert slack.plain_reason("Threshold Crossed", data) == "Threshold Crossed"
