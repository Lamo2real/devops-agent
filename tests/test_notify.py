"""notify.send: each target gets the right message in the right place, or NotDelivered with a sentence
a person can read. The Teams link is a password and must never show up anywhere."""

import json
import logging
import time

import boto3
import pytest
from botocore.exceptions import EndpointConnectionError
from botocore.stub import Stubber
from memory_db import db  # noqa: F401

from devops_agent_lambdas import notify, outbound, slack, teams

LINK = "https://default0123.09.environment.api.powerplatform.com:443/powerautomate/automations/direct/workflows/abc/triggers/manual/paths/invoke?api-version=1&sig=TOPSECRET"
CASE = {"sk": "20261223T030000Z-a-0123456789ab", "source": "alarm", "title": "orders-disk", "repo": "orders-service", "state": "HANDED_OVER",
        "attempt": 1, "firedCount": 1, "found": "Old logs fill the disk.", "links": {
            "alarm": "https://alarm.example/1", "investigation": "https://agent.example/2"}}
NOTE = notify.note("hand-over", notify.NEEDS_YOU, "The disk of the orders server is almost full.",
                   happened="disk_used_percent is 91, past the limit of 80.", found="Old logs fill the disk.",
                   did="Nothing was changed.", why="The fix is not on the list of changes the agent may make.",
                   todo=["Delete old logs in /var/log/orders.", "Turn on log rotation."])


class Sns:
    def __init__(self, error=None):
        self.published, self.error = [], error

    def publish(self, **kw):
        if self.error:
            raise self.error
        self.published.append(kw)


class Secrets:
    def __init__(self, value=LINK):
        self.value, self.asked = value, []

    def get_secret_value(self, SecretId):
        self.asked.append(SecretId)
        return {"SecretString": self.value}


@pytest.fixture
def aws(db, monkeypatch):  # noqa: F811
    for k, v in {"AWS_REGION": "eu-north-1", "ACCOUNT_ID": "123456789012", "NAME_PREFIX": "acme",
                 "ALERTS_TOPIC_ARN": "arn:aws:sns:eu-north-1:123456789012:acme-alerts"}.items():
        monkeypatch.setenv(k, v)
    clients = {"sns": Sns(), "secretsmanager": Secrets()}
    monkeypatch.delenv("CREW_URL", raising=False)
    monkeypatch.setattr(slack, "_CLIENTS", clients)
    db.items[("REPO", "orders-service")] = {"slackChannel": "C0123ABCD9", "slackMention": "U0456EFGH7", "teamsLabel": "Orders"}
    db.items[("SETTING", "notify")] = {"slackChannel": "C0DEFAULT1", "slackMention": "U0DEFAULT1", "teamsLabel": "Operations"}
    clients["db"] = db
    return clients


@pytest.fixture
def posted(monkeypatch):
    calls = []
    monkeypatch.setattr(teams, "post", lambda url, card: calls.append((url, card)))
    return calls


def test_the_projects_slack_channel(aws):
    assert notify.send(CASE, NOTE, notify.SLACK) is None
    sent = aws["sns"].published[0]
    assert sent["TopicArn"].endswith(":acme-slack-C0123ABCD9")
    assert "<@U0456EFGH7>" in sent["Message"] and "could not reach" not in sent["Message"]


def test_the_default_slack_channel_says_why_it_gets_the_message(aws):
    notify.send(CASE, NOTE, notify.SLACK_DEFAULT)
    sent = aws["sns"].published[0]
    assert sent["TopicArn"].endswith(":acme-slack-C0DEFAULT1") and "<@U0DEFAULT1>" in sent["Message"]
    assert "You read this here because we could not reach a channel of orders-service." in sent["Message"]
    assert "sentHere" not in NOTE


@pytest.mark.parametrize("case", [{}, {**CASE, "repo": ""}, {**CASE, "repo": "no-channel"}])
def test_the_default_channel_is_nothing_special_without_a_project_channel(aws, case):
    notify.send(case, NOTE, notify.SLACK_DEFAULT)
    assert "could not reach" not in aws["sns"].published[0]["Message"]


def test_teams_uses_the_link_of_the_project_or_the_default(aws, posted):
    notify.send(CASE, NOTE, notify.TEAMS)
    notify.send(CASE, NOTE, notify.TEAMS_DEFAULT)
    assert aws["secretsmanager"].asked == [teams.secret_name("acme", "orders-service"), teams.secret_name("acme", "default")]
    assert [url for url, _ in posted] == [LINK, LINK]
    assert "could not reach" not in json.dumps(posted[0][1]) and "could not reach" in json.dumps(posted[1][1])


def test_email_is_plain_text_that_says_everything(aws):
    notify.send(CASE, NOTE, notify.EMAIL)
    assert aws["sns"].published == [{
        "TopicArn": "arn:aws:sns:eu-north-1:123456789012:acme-alerts",
        "Subject": "You need to act: orders-disk (orders-service)",
        "Message": """Not fixed yet: you need to act
The disk of the orders server is almost full.
orders-service | Alarm orders-disk | went off 23 Dec 2026, 03:00 UTC

What happened:
disk_used_percent is 91, past the limit of 80.

What you need to do:
1. Delete old logs in /var/log/orders.
2. Turn on log rotation.

What the agent found:
Old logs fill the disk.

What we did:
Nothing was changed.

Why it was not fixed:
The fix is not on the list of changes the agent may make.

Links:
Investigation: https://agent.example/2
Alarm: https://alarm.example/1

Written with an AI agent. Check before you act."""}]


@pytest.mark.parametrize("headline", ["x" * 300, "caf\u00e9 \u2014 l\u2019alarme\n\tBcc: \x07 \u6771\u4eac " + "\u2026" * 60])
def test_sns_accepts_every_subject(aws, headline):
    notify.send(CASE, notify.note("k", notify.UPDATE, headline), notify.EMAIL)
    subject = aws["sns"].published[0]["Subject"]
    assert len(subject) <= 99 and subject.isascii() and subject.isprintable() and subject.startswith("Update - orders-service: ")


def test_a_message_about_no_case_has_no_project_and_no_links(aws, posted):
    note = notify.note("limit-80", notify.UPDATE, "16 of 20 investigations for today are used.")
    for target in (notify.SLACK_DEFAULT, notify.TEAMS_DEFAULT, notify.EMAIL):
        notify.send({}, note, target)
    body = json.loads(aws["sns"].published[0]["Message"])
    assert "threadId" not in body["metadata"] and "actions" not in posted[0][1]["attachments"][0]["content"]
    assert aws["sns"].published[1]["Message"] == ("Update\n16 of 20 investigations for today are used.\n\n"
                                                 "Written with an AI agent. Check before you act.")


@pytest.mark.parametrize("target, row", [(notify.SLACK, ("REPO", "orders-service")), (notify.TEAMS, ("REPO", "orders-service")),
                                         (notify.SLACK_DEFAULT, ("SETTING", "notify")), (notify.TEAMS_DEFAULT, ("SETTING", "notify"))])
def test_a_channel_that_was_removed_meanwhile(aws, posted, target, row):
    aws["db"].items[row] = {}
    with pytest.raises(notify.NotDelivered, match="any more"):
        notify.send(CASE, NOTE, target)
    del aws["db"].items[row]
    with pytest.raises(notify.NotDelivered, match="any more"):
        notify.send(CASE, NOTE, target)
    assert not posted and not aws["sns"].published and not aws["secretsmanager"].asked


@pytest.mark.parametrize("target", [notify.SLACK, notify.EMAIL])
@pytest.mark.parametrize("code, says", [("NotFound", "any more|does not exist"), ("AuthorizationError", "does not allow"), ("Throttled", "did not accept")])
def test_sns_refuses(aws, monkeypatch, target, code, says):
    sns = boto3.client("sns", region_name="eu-north-1")
    monkeypatch.setattr(slack, "_CLIENTS", {"sns": sns})
    with Stubber(sns) as stub:
        stub.add_client_error("publish", code, "topic arn:aws:sns:eu-north-1:123456789012:x")
        with pytest.raises(notify.NotDelivered, match=says) as exc:
            notify.send(CASE, NOTE, target)
    assert "arn:" not in str(exc.value)


def test_aws_does_not_answer(aws):
    aws["sns"].error = EndpointConnectionError(endpoint_url="https://sns.example")
    with pytest.raises(notify.NotDelivered) as exc:
        notify.send(CASE, NOTE, notify.EMAIL)
    assert str(exc.value) == "AWS did not accept the message."


def test_a_deleted_teams_secret(aws, monkeypatch):
    client = boto3.client("secretsmanager", region_name="eu-north-1")
    monkeypatch.setattr(slack, "_CLIENTS", {"secretsmanager": client})
    with Stubber(client) as stub:
        stub.add_client_error("get_secret_value", "ResourceNotFoundException", "gone")
        with pytest.raises(notify.NotDelivered, match="not set up in AWS any more"):
            notify.send(CASE, NOTE, notify.TEAMS)


def test_no_alert_email_is_set_up(aws, monkeypatch):
    monkeypatch.delenv("ALERTS_TOPIC_ARN")
    with pytest.raises(notify.NotDelivered, match="No alert e-mail"):
        notify.send(CASE, NOTE, notify.EMAIL)


@pytest.mark.parametrize("missing", ["NAME_PREFIX", "ACCOUNT_ID"])
def test_a_missing_setting_is_one_failed_message(aws, monkeypatch, missing):
    monkeypatch.delenv(missing)
    with pytest.raises(notify.NotDelivered, match="settings"):
        notify.send(CASE, NOTE, notify.SLACK)


@pytest.mark.parametrize("target", [notify.SERVICENOW, notify.NOBODY, "pigeon"])
def test_other_targets_are_a_mistake_of_the_caller(aws, target):
    with pytest.raises(ValueError):
        notify.send(CASE, NOTE, target)


@pytest.mark.parametrize("answer", [outbound.Reply(404, {}, LINK.encode()), outbound.Reply(302, {"location": LINK}), outbound.Reply(503),
                                    outbound.Unreachable("no answer", True), RuntimeError(LINK)])
def test_the_teams_link_never_shows(aws, monkeypatch, caplog, answer):
    caplog.set_level(logging.DEBUG)

    def request(method, url, headers, body):
        assert url == LINK and LINK.encode() not in body
        if isinstance(answer, Exception):
            raise answer
        return answer
    real = teams.post
    monkeypatch.setattr(teams, "post", lambda url, card: real(url, card, request))
    with pytest.raises(notify.NotDelivered) as exc:
        notify.send(CASE, NOTE, notify.TEAMS)
    assert exc.value.__suppress_context__ or exc.value.__context__ is None
    for text in (str(exc.value), caplog.text):
        assert "TOPSECRET" not in text and "powerplatform" not in text


def test_a_teams_link_that_is_not_one_is_not_called(aws, monkeypatch):
    aws["secretsmanager"].value = "https://evil.example/TOPSECRET"
    monkeypatch.setattr(outbound, "request", lambda *a, **k: pytest.fail("called"))
    with pytest.raises(notify.NotDelivered, match="evil.example") as exc:
        notify.send(CASE, NOTE, notify.TEAMS)
    assert "TOPSECRET" not in str(exc.value)


# --- the parts every channel shares ---------------------------------------------------------------

def test_it_says_when_there_is_nothing_to_do():
    def todo(kind, steps=()):
        return {part: value for part, _, value in notify.sections({}, notify.note("k", kind, "h", todo=steps))}.get("todo")
    assert todo(notify.WORKING) == "Nothing yet."
    assert todo(notify.FIXED) == todo(notify.SETTLED) == "Nothing."
    assert todo(notify.UPDATE) is todo(notify.TEST) is None
    assert todo(notify.PR_READY) == todo(notify.NEEDS_YOU) == ["Look at it and decide what to do."]
    assert todo(notify.FIXED, ["Check your\npipeline."]) == ["Check your pipeline."]


def test_markdown_of_the_agent_is_taken_out():
    text = "## Root cause\n**The disk** is full.\n- see src/**/logs and a ** b ** c, 2**3**2\n# x"
    found = notify.sections({}, notify.note("k", notify.UPDATE, "h", found=text))[0][2]
    assert found == "Root cause\nThe disk is full.\n- see src/**/logs and a ** b ** c, 2**3**2\nx"


def test_a_shortened_text_says_where_the_rest_is():
    note = notify.note("k", notify.UPDATE, "h", found="word " * 400)
    assert notify.sections(CASE, note)[0][2].endswith("\u2026 (The crew room has the full text.)")
    assert notify.sections({}, note)[0][2].endswith("\u2026")  # nothing is stored for a message about no case


def test_about_names_the_ticket_and_counts_the_firings():
    ticket = {"sk": "20261201T090500Z-t-0123456789ab", "source": "ticket", "title": "INC0010023: Shop is slow", "firedCount": 0}
    assert notify.about(ticket) == "Ticket INC0010023: Shop is slow | opened 1 Dec 2026, 09:05 UTC"
    assert notify.about({**CASE, "firedCount": 3}).endswith("went off 3 times since 23 Dec 2026, 03:00 UTC")
    assert notify.about({}) == "" and notify.about({"repo": "orders-service"}) == "orders-service"


def test_an_address_that_is_a_link_anyway_leaves_the_headline():
    case = {"links": {"pr": "https://github.com/acme/orders/pull/7"}}
    note = notify.note("again-2", notify.UPDATE, "It went off again. The fix is still waiting: https://github.com/acme/orders/pull/7")
    assert notify.headline(case, note) == "It went off again. The fix is still waiting."
    assert notify.headline({}, note) == note["headline"]


# --- what each message asks, and where it leads ---------------------------------------------------

LATE = notify.note("findings-exe-1", notify.UPDATE, "A person has to decide or do this.", todo=["Stop the nightly export."])
PR = {"pr": "https://github.com/acme/orders/pull/7", "investigation": "https://agent.example/2"}


def labels(case, note=None):
    return [label for label, _ in notify.links_of(case, note)]


@pytest.mark.parametrize("url", ["https://d111.cloudfront.net/", "https://d111.cloudfront.net"])
def test_every_message_links_to_its_case_in_the_crew_room(aws, posted, monkeypatch, url):
    monkeypatch.setenv("CREW_URL", url)
    want = "https://d111.cloudfront.net/#cases/20261223T030000Z-a-0123456789ab"
    assert notify.links_of(CASE)[0] == ("Open in the crew room", want)
    for target in (notify.SLACK, notify.TEAMS, notify.EMAIL):
        notify.send(CASE, NOTE, target)
    assert f"<{want}|Open in the crew room>" in json.loads(aws["sns"].published[0]["Message"])["content"]["description"]
    assert f"Links:\nOpen in the crew room: {want}\n" in aws["sns"].published[1]["Message"]
    assert posted[0][1]["attachments"][0]["content"]["actions"][0]["url"] == want
    assert notify.links_of({}) == [("Open the crew room", "https://d111.cloudfront.net/")]
    assert notify.links_of({"sk": "a/b#c"})[0][1].endswith("/#cases/a%2Fb%23c")


@pytest.mark.parametrize("url", ["", " ", "http://d111.cloudfront.net/", "https://", "https://a.example/|<!channel>", "javascript:alert(1)"])
def test_no_crew_room_address_means_no_link_to_it(monkeypatch, url):
    monkeypatch.setenv("CREW_URL", url)
    assert labels(CASE) == ["Investigation", "Alarm"] and notify.links_of({}) == []


def test_the_link_people_need_comes_first(monkeypatch):
    monkeypatch.setenv("CREW_URL", "https://d111.cloudfront.net/")
    case = {**CASE, "links": {**PR, "repo": "https://github.com/acme/orders"}}
    assert labels(case) == ["Open in the crew room", "Pull request", "Investigation", "Repository"]
    ready = notify.note("pr", notify.PR_READY, "h")
    assert labels(case, ready)[:2] == ["Pull request", "Open in the crew room"]
    assert labels(CASE, ready)[0] == "Open in the crew room"


@pytest.mark.parametrize("kind, key, todo, act", [
    (notify.UPDATE, "findings-exe-1", ["Do it."], True), (notify.UPDATE, "update-needs-human", ["Do it."], True),
    (notify.UPDATE, "findings-exe-1", [], False), (notify.UPDATE, "disk", ["Set the size in code."], False),
    (notify.UPDATE, "alarm-ok", [], False), (notify.FIXED, "fixed", ["Tidy up."], False), (notify.NEEDS_YOU, "x", [], True), (notify.PR_READY, "x", [], True)])
def test_who_asks_a_person_to_act(kind, key, todo, act):
    assert notify.asks(notify.note(key, kind, "h", todo=todo)) is act


def test_late_findings_with_steps_reach_a_person_like_a_hand_over(aws, posted, monkeypatch):
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")
    assert notify.targets(CASE, LATE) == [notify.SLACK, notify.TEAMS, notify.EMAIL]
    for target in notify.targets(CASE, LATE):
        notify.send(CASE, LATE, target)
    content = json.loads(aws["sns"].published[0]["Message"])["content"]
    assert content["title"] == ":warning: Update: you need to act - orders-service" and "<@U0456EFGH7>" in content["description"]
    head = posted[0][1]["attachments"][0]["content"]["body"][0]
    assert (head["text"], head["color"]) == ("Update: you need to act", "Attention")
    assert aws["sns"].published[1]["Subject"] == "You need to act: orders-disk (orders-service)"
    aws["db"].items[("SETTING", "notify")]["alwaysEmail"] = False
    assert notify.targets(CASE, LATE) == [notify.SLACK, notify.TEAMS]


@pytest.mark.parametrize("case, kind, subject", [
    (CASE, notify.PR_READY, "Fix ready to check: orders-disk (orders-service)"),
    ({**CASE, "repo": ""}, notify.NEEDS_YOU, "You need to act: orders-disk"),
    ({**CASE, "source": "ticket", "title": "INC0010023: Shop\nis slow"}, notify.NEEDS_YOU, "You need to act: INC0010023: Shop is slow (orders-service)"),
    ({**CASE, "title": "INC0010023: \u6771\u4eac"}, notify.NEEDS_YOU, "You need to act: INC0010023: (orders-service)"),
    ({}, notify.NEEDS_YOU, "Not fixed yet: you need to act - Something."), (CASE, notify.WORKING, "We're on it - orders-service: Something.")])
def test_the_subject_names_the_alarm_or_ticket_when_someone_has_to_act(aws, case, kind, subject):
    notify.send(case, notify.note("k", kind, "Something."), notify.EMAIL)
    assert aws["sns"].published[0]["Subject"] == subject


def test_the_steps_come_before_long_findings():
    note = notify.note("k", notify.NEEDS_YOU, "h", happened="a", found="word " * 300, did="b", why="c", todo=["Do it."], waiting="d")
    assert [part for part, _, _ in notify.sections(CASE, note)] == ["happened", "todo", "found", "did", "why", "waiting"]
    assert [part for part, _, _ in notify.sections(CASE, {**note, "kind": notify.FIXED})] == ["happened", "found", "did", "why", "todo", "waiting"]
    text = notify._email(CASE, note)[1]
    assert len(text) < 1100 and "(The crew room has the full text.)" in text


def test_a_start_that_failed_does_not_say_we_are_on_it(aws, posted):
    note = notify.note("start-delayed", notify.WORKING, "We could not start yet, we keep trying.")
    for target in (notify.SLACK, notify.TEAMS, notify.EMAIL):
        notify.send(CASE, note, target)
    everything = json.dumps([aws["sns"].published, posted])
    assert "Not started yet" in everything and "on it" not in everything and "Nothing yet" not in everything
    assert everything.count("If this is urgent, look at it yourself now.") == 3
    assert notify.sections(CASE, {**note, "todo": ["Look now."]})[-1][2] == ["Look now."]


def test_steps_are_numbered_once():
    note = notify.note("k", notify.NEEDS_YOU, "h", todo=["1. Stop the export.", "2) Read in pages.", "- Add 1.5 GB.", "1.5 GB is enough.",
                                                         "**3.** Tell the team.", "-v shows more."])
    assert notify.sections({}, note)[0][2] == ["Stop the export.", "Read in pages.", "Add 1.5 GB.", "1.5 GB is enough.", "Tell the team.", "-v shows more."]


# --- secrets ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "**Password:** hunter2X", "**Password**: hunter2X", "__Password__: hunter2X", "**Password:** **hunter2X**", "- **DB_PASSWORD**: hunter2X", "`DB_PASSWORD`: hunter2X",
    "DB_PASSWORD=`hunter2X`", "PGPASSWORD=hunter2X psql", "MasterUserPassword: hunter2X", '"masterUserPassword": "hunter2X"', "dbPassword=hunter2X", "dbPass=hunter2X",
    'os.environ["DB_PASSWORD"] = "hunter2X"', '"accessToken":"hunter2X"', '"SessionToken": "hunter2X"', "authToken=hunter2X", "X-Amz-Security-Token=hunter2X",
    '{"SecretString": "{\\"username\\":\\"a\\",\\"password\\":\\"hunter2X\\"}"}', '{\\"username\\":\\"a\\",\\"password\\":\\"my hunter2X\\"}',
    "--password hunter2X", '--master-user-password "my hunter2X"', "`mysql --password hunter2X`", "passwords: hunter2X", "Endpoint=sb://x/;SharedAccessKey=hunter2X=",
    "encryption_key=hunter2X", "private_key: hunter2X", "API key: hunter2X", "**API key:** hunterhunterX", "| DB_PASSWORD | hunter2X |", "| **Token** | my hunter2X |",
    "{'name': 'DB_PASSWORD', 'value': 'hunter2X'}", '{\n "name": "API_TOKEN",\n "value": "my hunter2X"\n}', "- name: DB_PASSWORD\n  value: hunter2X",
    '{"ParameterKey": "DbPassword", "ParameterValue": "hunter2X"}', "https://hooks.slack.com/services/T0/B0/hunter2X", "https://hooks.slack-gov.com/workflows/T0/hunter2X",
    "npm_abcdefghij0123456789hunter2X", "https://b.s3.amazonaws.com/x?X-Amz-Date=1&X-Amz-Signature=hunter2X", '"password":"two hunter2X"', '"password": "a \\" hunter2X"',
    '"password": "cut hunter2X', "password%3Dhunter2X", "Authorization: Basic hunterhunterX", "authorization: Bearer hunterX", "'Authorization': 'Bearer hunter2X'",
    "Bearer hunterXhunterX", "token: hunter2X", "use token: hunterhunter", "token: hunterX and go", "secret: my2nd/hunter2X", "client_secret: hunterX", "token=hunterX", "password: hunterX", "error:password=hunterX",
    "SECRET_KEY_BASE=hunter2X", "signing_key=hunter2X", "Signing key: hunter2X", "passcode=hunter2X", '"password":["hunter2X"]', '"passwords": [\n "hunter2X",\n "my hunter2X"\n]',
    '{\\"password\\":[\\"hunter2X\\"]}', "<Password>hunter2X</Password>", '<db:MasterUserPassword type="s">my hunter2X</db:MasterUserPassword>',
    "redis://:hunter2X@h:6379", "postgres://u:hunter@2X@h/db", "password: null, PGPASSWORD: hunter2X", "credentials: password: hunter2X"])
def test_a_secret_is_removed_however_it_is_written(text):
    out = notify.redact(f"See {text}\nthen go on" if not text.startswith(("|", "- name")) else text)
    assert notify.REMOVED in out
    assert not [word for word in ("hunter", "2X", "X") if word in out.replace("X-Amz", "").replace("See ", "")], out
    assert notify.redact(out) == out


@pytest.mark.parametrize("text", [
    "Allow the task role to read arn:aws:secretsmanager:eu-north-1:123456789012:secret:orders/db-AbCdEf.",
    "DB_PASSWORD comes from arn:aws:secretsmanager:eu-north-1:123456789012:secret:orders/db-AbCdEf:password::",
    "Turn on Basic authentication for /admin.", "Follow the basic troubleshooting steps in the runbook.", "Bearer authentication failed", "Basic configuration.",
    "GET /oauth/token: 500 errors since 03:00", "Error loading credentials: timed out after 5 s", "Invalid token: signature expired",
    "The cause is an expired token: renew it in the console.", "The secret: rotation failed", "compass: north", "bypass=true", "bypass: yes", "maxTokens: 4096",
    '"NextToken": null', "password: null", "ManageMasterUserPassword: true", "--password-stdin", "refresh-token expired", "Set secret_name = orders-db",
    "| Password | Notes |\n|---|---|\n", "cat log | grep password | wc -l", "http://localhost:8080/health,ops@example.com", '"password": "", "host": "db"', "if token == null",
    "Run login <token> and then <command>."])
def test_what_people_need_to_read_stays(text):
    assert notify.redact(text) == text


@pytest.mark.parametrize("text", ["a-" * 4000, "password" * 1000, "password" + " " * 8000, "password:" + "*" * 8000, "a://b:" * 1500, "eyJ" + "a" * 8000, "token: " * 1200,
                                  "-----BEGIN PRIVATE KEY-----" * 300, "-----BEGIN " + "A " * 4000, 'password="' + "\\" * 8000, "| password " * 800, "name=" * 1600,
                                  "--a-" * 2000, "x_" * 4000 + "password", "name" + " " * 8000, "`" * 8000, "authorization " * 600, "arn:aws:secretsmanager:" * 400,
                                  'password: ["' + 'a" "' * 2000, "password: [" + " " * 8000, "<password>" * 800, "<" + "a-" * 4000, "<password " + "a " * 4000])
def test_long_text_is_quick(text):
    start = time.perf_counter()
    notify.redact(text)
    assert time.perf_counter() - start < 2


def test_no_channel_shows_a_secret_the_agent_quoted(aws, posted):
    note = notify.note("k", notify.NEEDS_YOU, "The task cannot log in.", found="## Cause\n- **Password:** hunter2X\n- env PGPASSWORD=hunter2X\n- MasterUserPassword: hunter2X",
                       todo=["Allow the task role to read arn:aws:secretsmanager:eu-north-1:123456789012:secret:orders/db-AbCdEf."])
    for target in (notify.SLACK, notify.TEAMS, notify.EMAIL):
        notify.send(CASE, note, target)
    for text in (*(p["Message"] for p in aws["sns"].published), json.dumps(posted[0][1])):
        assert "hunter2X" not in text and "secret:orders/db-AbCdEf" in text
