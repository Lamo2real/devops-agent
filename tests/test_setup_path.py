"""Setup, the numbered path: what is done, what is next, and the test case at its end (crew/setup_path.py)."""

import copy
import json
import os
import re

import pytest

import crew_dev
import crew_samples
from crew_samples import GAME, SHOP, alarm
from devops_agent_lambdas import accounts, cases, notify, slack
from devops_agent_lambdas.crew import app, assistant_places, desk_routes, setup_path
from devops_agent_lambdas.table import db
from devops_agent_lambdas.crew.agents import GITHUB_BY_TOKEN, GITHUB_NOT_CONNECTED, GITHUB_UNKNOWN
from test_crew import call, d, recruit  # noqa: F401 - d is a fixture
from test_crew_desk import NOTIFY, OWNER, SIGN_IN, arrived, connect_channel, denied, failing, full, get, hears, lines, now, steps  # noqa: F401 - full is a fixture

OPTIONAL = ["servicenow", "jira", "tools", "accounts", "code-fixes"]
STATES = {"done", "todo", "waiting", "problem", "skipped"}
WHO = {"you", "aws-admin", "github-owner", "slack-admin", "servicenow-admin", "atlassian-admin", "account-admin", "admin"}


@pytest.fixture
def new(d, monkeypatch):  # noqa: F811
    """A crew room on its first day: nothing is connected."""
    monkeypatch.setenv("GITHUB_SERVICE_ID", "")
    monkeypatch.setenv("SLACK_TEAM_ID", "")
    return d


def start_agent(name="Pixel", repo=GAME):
    agent = recruit(name, (repo,))
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", {"repos": [repo]})
    assert status == 200, body
    return agent["id"]


def current():
    return get("/api/setup")["current"]


def start_test(repo=GAME):
    return call("POST", "/api/setup/try", {"repo": repo})


# --- the path --------------------------------------------------------------------------------

def test_a_new_crew_room_is_led_through_every_step_and_is_ready_once(new):
    first = get("/api/setup")
    assert [s["id"] for s in first["steps"]] == ["aws", "github", "project", "agent", "messages", "alarms", "try", *OPTIONAL]
    assert [s["id"] for s in first["steps"] if s["optional"]] == OPTIONAL
    for s in first["steps"]:
        assert set(s) == {"id", "optional", "state", "who", "proof", "help", "details", "adminText", "data"} and s["state"] in STATES
        assert 1 <= len(s["who"]) <= 2 and set(s["who"]) <= WHO and {t["who"] for t in s["adminText"]} <= WHO
    assert first["steps"][0]["proof"] == "Account 1234 5678 9012, Stockholm (eu-north-1). You are signed in."
    assert first["readyAt"] == 0 and first["current"] == "github"

    new["devops"].github_owners.append(("Acme-AB", {}))  # GitHub does not mind upper case
    assert get("/api/setup", fresh="1")["current"] == "project" and steps()["github"]["proof"] == "Connected to acme-ab"
    agent = recruit()
    assert current() == "agent" and steps()["agent"]["data"]["repo"] == GAME
    assert call("PUT", f"/api/agents/{agent['id']}", {"repos": [GAME]})[0] == 200
    assert current() == "messages" and steps()["agent"]["proof"] == f"Pixel works on {GAME}"
    oncall = connect_channel("https://app.slack.com/client/T0NEWTEAM1/C0123ABCD9", "#oncall")  # the first one is for everything
    assert current() == "messages" and "Send a test" in steps()["messages"]["help"]
    arrived(oncall)
    assert current() == "alarms" and steps()["messages"]["proof"] == "#oncall"
    call("POST", "/api/alarms/check")
    assert current() == "try" and re.fullmatch(r"\d+ of \d+ have a project", steps()["alarms"]["proof"])  # some have none: that holds nobody up
    assert start_test()[0] == 202
    desk = crew_samples.DevDesk(new)
    for second in range(0, 60, 5):
        desk.tick(now() + second)
    done = get("/api/setup")
    assert done["readyAt"] > 0 and done["current"] == "" and {s["state"] for s in done["steps"][:7]} == {"done"}

    # Later trouble is a card, and never the way back to the start.
    cases.db().transact([{"update": ("SETTING", "alarm-check"), "remove": ["at"]}])
    call("DELETE", f"/api/channels/{oncall}")
    later = get("/api/setup")
    assert (later["readyAt"], later["current"]) == (done["readyAt"], "") and steps()["messages"]["state"] == "problem"
    assert steps()["messages"]["help"] == (
        "Alarms without a project go by e-mail only, and nobody has said that it arrives. Choose a channel for every project.")


def test_the_last_channel_that_goes_is_a_problem_until_e_mail_is_proven(new, monkeypatch):
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")
    oncall = connect_channel("https://app.slack.com/client/T0NEWTEAM1/C0123ABCD9", "#oncall")
    arrived(oncall)
    cases.save("SETTING", "notify", {"emailConfirmedAt": now() - 100}, "x", "x")
    says = lambda: (steps()["messages"]["state"], steps()["messages"]["help"])  # noqa: E731
    call("DELETE", f"/api/channels/{oncall}")
    assert says()[0] == "done"  # on the way there, e-mail is enough
    cases.save("SETTING", "setup", {"readyAt": now()}, "x", "x")
    assert says()[0] == "problem" and "so messages go by e-mail" in says()[1]
    cases.save("SETTING", "notify", {"emailConfirmedAt": 0}, "x", "x")
    assert says()[0] == "problem" and "nobody has said that it arrives" in says()[1]
    cases.save("SETTING", "notify", {"emailConfirmedAt": now() + 100}, "x", "x")
    assert says() == ("done", "")
    monkeypatch.setenv("ALERT_EMAILS_SET", "false")
    assert says() == ("problem", "Alarms without a project reach nobody. Choose a channel for every project.")
    again = connect_channel("https://app.slack.com/client/T0NEWTEAM1/C0123ABCD8", "#two")
    assert says()[0] == "problem" and "Send a test message" in says()[1]  # everything goes there now
    arrived(again)
    assert says()[0] == "done"


def test_the_open_step_is_the_first_one_that_is_not_done(d):
    call("POST", "/api/alarms/check")
    arrived()
    assert current() == "project"  # what is done already stays done, and is passed later
    assert steps()["messages"]["state"] == steps()["alarms"]["state"] == "done"
    assert steps()["messages"]["proof"] == "E-mail"


def test_every_step_looks_on_its_own(d, monkeypatch):
    def broken(*_):
        raise RuntimeError("table")
    for name in setup_path.LOOKS:
        with monkeypatch.context() as m:
            m.setitem(setup_path.LOOKS, name, broken)
            found = steps()
            assert (found[name]["state"], found[name]["help"]) == ("problem", "We could not look just now. Try again.")
            assert not any(s["help"] == "We could not look just now. Try again." for key, s in found.items() if key != name)
            assert found[name]["data"] == {"tools": {"names": []}, "jira": {"site": "", "routes": []}, "accounts": {"accounts": []}}.get(name, {})  # the page reads these
    monkeypatch.setattr(app, "github_reader", broken)
    assert steps()["project"]["state"] == "todo" and steps()["project"]["data"]["privateVisible"] is None


def test_whether_private_projects_are_listed_is_said(d):
    assert steps()["project"]["data"]["privateVisible"] is False
    d["secrets"].secrets[os.environ["GITHUB_SECRET_ARN"]] = {"value": '{"token": "x"}', "tags": []}
    app._GITHUB.clear()
    assert steps()["project"]["data"]["privateVisible"] is True


def test_only_the_optional_steps_can_be_left_for_later(d):
    for bad in ({"step": "github", "skip": True}, {"step": "messages", "skip": True}, {"step": ["servicenow"], "skip": True}, {"step": "servicenow"}):
        assert call("PUT", "/api/setup/skip", bad)[0] == 400
    status, body, _ = call("PUT", "/api/setup/skip", {"step": "servicenow", "skip": True})
    assert status == 200 and {s["id"]: s["state"] for s in body["steps"]}["servicenow"] == "skipped"
    assert "skipped ServiceNow in Setup" in lines()
    assert call("PUT", "/api/setup/skip", {"step": "servicenow", "skip": False})[0] == 200 and steps()["servicenow"]["state"] == "todo"


def test_done_wins_over_skipped(d, monkeypatch):
    call("PUT", "/api/setup/skip", {"step": "code-fixes", "skip": True})
    assert steps()["code-fixes"]["state"] == "skipped"
    monkeypatch.setenv("CODE_FIXES", "true")
    d["secrets"].secrets[os.environ["GITHUB_SECRET_ARN"]] = {"value": '{"token": "x"}', "tags": []}
    assert steps()["code-fixes"]["state"] == "done"


def test_a_skip_does_not_hide_that_an_admin_has_to_act(d):
    agent = start_agent()
    assert call("PUT", "/api/setup/skip", {"step": "accounts", "skip": True})[0] == 200
    assert steps()["accounts"]["state"] == "skipped"
    other = "210987654321"
    cases.save("ACCOUNT", other, {"name": "Production", "region": "eu-north-1", "repo": "", "roleArn": f"arn:aws:iam::{other}:role/read", "state": accounts.CONNECTED}, "x", "x")
    d["store"].set_fields("AGENT", agent, {"accounts": [other]})
    step = steps()["accounts"]
    assert step["state"] == "waiting" and step["adminText"]


# --- GitHub ----------------------------------------------------------------------------------

def test_github_is_found_on_a_later_page_and_server_editions_do_not_count(new):
    new["devops"].github_owners += [("acme-ab", {"targetUrl": "https://github.acme.example"}), ("other-org", {}), ("ACME-ab", {})]
    look = new["crew"].github_service()
    assert (look["state"], look["serviceId"]) == ("connected", "svc-github-acme-ab")
    assert new["devops"].names() == ["list_services"] * 3
    assert get("/api/board")["github"]["connected"] is True and new["devops"].names() == ["list_services"] * 3  # kept for a minute
    get("/api/board", fresh="1")
    assert len(new["devops"].names()) == 6


def test_the_wrong_github_account_is_named(new):
    new["devops"].github_owners.append(("other-org", {}))
    words = "GitHub is connected, but to other-org. This crew room is set up for acme-ab."
    assert (steps()["github"]["state"], steps()["github"]["help"]) == ("problem", words)
    agent = recruit()
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", {"repos": [GAME]})
    assert status == 409 and body["error"] == words


def test_a_token_is_not_taken_for_the_github_app(new, monkeypatch):
    monkeypatch.setenv("GITHUB_MODE", "token")
    new["devops"].github_owners.append(("acme-ab", {}))
    step = steps()["github"]
    assert step["state"] == "problem" and step["help"] == GITHUB_BY_TOKEN and step["who"] == ["admin"]
    assert "GITHUB_MODE=app" in step["adminText"][0]["text"] and new["devops"].names() == []


def test_when_aws_does_not_answer_github_is_unknown_and_not_missing(new):
    new["devops"].fail_on = "list_services"
    assert (steps()["github"]["state"], steps()["github"]["help"]) == ("problem", "We could not look just now. Try again.")
    assert get("/api/board")["github"] == {"owner": "acme-ab", "connected": False, "state": "unknown", "problem": GITHUB_UNKNOWN, "actionsHook": False}
    new["devops"].fail_on = None
    assert steps()["github"]["help"] == "Not connected yet."  # the failure was not kept
    assert get("/api/board")["github"]["problem"] == GITHUB_NOT_CONNECTED


def test_without_an_owner_the_admin_is_asked_for_one(new, monkeypatch):
    monkeypatch.setenv("GITHUB_OWNER", "")
    step = steps()["github"]
    assert step["who"] == ["admin"] and "GITHUB_OWNER=" in step["adminText"][0]["text"] and steps()["project"]["state"] == "todo"


def test_the_message_for_the_github_owner_has_what_they_need(new):
    text = steps()["github"]["adminText"][0]["text"]
    assert "acme-ab" in text and "Stockholm (eu-north-1)" in text and "Organization" in text


def test_a_project_aws_cannot_see_is_said_with_who_can_help(d, monkeypatch):
    real = d["devops"].associate_service

    def refuse(code, message="not accessible"):
        def answer(**kw):
            if "github" in kw["configuration"]:
                raise crew_dev.ClientError({"Error": {"Code": code, "Message": message}}, "AssociateService")
            return real(**kw)
        return answer
    agent = recruit()
    monkeypatch.setattr(d["devops"], "associate_service", refuse("ValidationException"))
    words = f"AWS cannot see {GAME} on GitHub. Ask your GitHub owner to add it to the AWS app."
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", {"repos": [GAME]})
    assert status == 502 and words in body["error"]
    step = steps()["agent"]
    assert (step["state"], step["help"], step["who"]) == ("problem", words, ["github-owner"]) and GAME in step["adminText"][0]["text"]
    assert get("/api/board")["agents"][0]["errorDetail"].startswith("ValidationException")
    # An Agent Space or a connection that somebody deleted in AWS is not the GitHub owner's to repair.
    for message in ("Agent space sp-1 not found", "AgentSpace does not exist", "Service svc-1 was not found", "Invalid serviceId"):
        monkeypatch.setattr(d["devops"], "associate_service", refuse("ResourceNotFoundException", message))
        assert "cannot see" not in call("PUT", f"/api/agents/{agent['id']}", {"repos": [GAME]})[1]["error"], message
        assert steps()["agent"]["who"] == ["you"]
    monkeypatch.setattr(d["devops"], "associate_service", refuse("ThrottlingException"))  # busy is something else
    assert "cannot see" not in call("PUT", f"/api/agents/{agent['id']}", {"repos": [GAME]})[1]["error"]
    monkeypatch.setattr(d["devops"], "associate_service", real)
    assert call("PUT", f"/api/agents/{agent['id']}", {"repos": [GAME]})[0] == 200 and steps()["agent"]["state"] == "done"


# --- Slack -----------------------------------------------------------------------------------

def test_the_workspace_is_asked_for_only_when_nothing_says_it(new):
    link = {"kind": "slack", "address": "https://acme.slack.com/archives/C0123ABCD9"}
    status, body, _ = call("POST", "/api/channels", link)
    assert status == 400 and body["code"] == "need-team" and new["devops"].slack_channels == []
    assert call("POST", "/api/channels", {**link, "slackTeamId": "nonsense"})[1]["code"] == "need-team"
    assert call("POST", "/api/channels", {**link, "slackTeamId": "t0newteam1"})[0] == 201
    assert (new["devops"].slack_channels, new["devops"].slack_teams) == (["C0123ABCD9"], ["T0NEWTEAM1"])
    assert cases.setting("slack") == {"pk": "SETTING", "sk": "slack", "teamId": "T0NEWTEAM1"} and get("/api/board")["slack"]["connected"]
    assert get("/api/board")["setupReadyAt"] == 0
    connect_channel("C0456EFGH1")  # known from now on
    assert new["devops"].slack_teams == ["T0NEWTEAM1"] * 2


def test_a_wrong_first_workspace_can_be_corrected_until_a_channel_works(new):
    connect_channel("C0123ABCD9", slackTeamId="T0WRONGONE")
    first = connect_channel("https://app.slack.com/client/T0NEWTEAM1/C0123ABCD9")
    assert steps()["messages"]["data"]["slackTeamId"] == "T0NEWTEAM1"
    arrived(first)
    status, body, _ = call("POST", "/api/channels", {"kind": "slack", "address": "https://app.slack.com/client/T0OTHERONE/C0456EFGH1"})
    assert status == 409 and body["error"] == "This channel is in another Slack workspace. One crew room works with one workspace."
    connect_channel("https://app.slack.com/client/E0ENTERPRIS/C0456EFGH1")  # an organization is no workspace


def test_another_workspace_for_the_same_channel_needs_a_new_test(new):
    channel = connect_channel("C0123ABCD9", slackTeamId="T0WRONGONE")
    assert "workspace ID" in " ".join(arrived(channel, yes=False)[1]["causes"])

    def silent(*_):
        raise notify.NotDelivered("Slack is not there.")
    new["slack_publish"] = silent
    assert connect_channel("C0123ABCD9", slackTeamId="T0NEWTEAM1") == channel
    assert new["devops"].slack_teams[0] == "T0WRONGONE" and new["devops"].slack_teams[-1] == "T0NEWTEAM1"
    status, body, _ = call("POST", f"/api/channels/{channel}/confirm", {"arrived": True})  # that was about the old workspace
    assert status == 409 and body["error"] == "Send a test message first."


def test_the_workspace_of_the_settings_still_counts(d):
    connect_channel("C0123ABCD9")
    assert d["devops"].slack_teams == ["T0DEVTEAM1"] and not cases.setting("slack")


def test_a_channel_keeps_its_name_until_a_person_changes_it(d):
    channel = connect_channel("C0123ABCD9", "#oncall")
    hears(NOTIFY, channel, mentions={channel: "U0123ABCD9"})
    assert get(NOTIFY)["channels"][0]["name"] == "#oncall"
    call("PUT", f"/api/channels/{channel}", {"name": "#shop"})
    assert get(NOTIFY)["channels"][0]["name"] == "#shop"
    hears(NOTIFY, connect_channel("C0456EFGH1"))
    assert get(NOTIFY)["channels"][0]["name"] == "C0456EFGH1"


def agent_in_slack(**query):
    step = next(s for s in get("/api/setup", **query)["steps"] if s["id"] == "messages")
    return next((x["state"], x["ok"], x["plain"]) for x in step["details"] if x["id"] == "slack-agent")


def test_an_agent_posts_in_slack_only_after_somebody_authorized_it(d):
    assert agent_in_slack() == ("off", None, "Not set up")
    agent = start_agent()
    d["devops"].slack_status = "pending-confirmation"
    assert hears(OWNER, connect_channel("C0123ABCD9"))["agentSlack"] == "waiting"
    shown = get("/api/board")["agents"][0]
    assert shown["slackChannel"] == "" and shown["slackStatus"] == "pending-confirmation"
    assert agent_in_slack() == ("pending-confirmation", None, "Press Authorize on the message from AWS in your channel.")
    d["devops"].slack_status = "valid"
    assert agent_in_slack()[:2] == ("ok", True)
    assert get("/api/board")["agents"][0]["slackChannel"] == "C0123ABCD9"
    calls = len(d["devops"].calls)
    steps()  # a valid link is not asked about again
    assert len(d["devops"].calls) == calls
    d["devops"].slack_status = "invalid"
    assert agent_in_slack(fresh="1")[:2] == ("invalid", False)  # but it is when a person looks again
    assert steps()["messages"]["state"] == "problem" and d["store"].get("AGENT", agent)["applying"] == 0


def test_looking_at_setup_never_holds_up_a_save(d, monkeypatch):
    agent = start_agent()
    hears(OWNER, connect_channel("C0123ABCD9"))
    real, seen = d["devops"].get_association, []

    def meanwhile(**kw):
        d["devops"].get_association = real
        seen.append(call("PUT", f"/api/agents/{agent}", {"orders": "Be brief."})[0])
        return real(**kw)
    monkeypatch.setattr(d["devops"], "get_association", meanwhile)
    get("/api/setup", fresh="1")
    assert seen == [200]

    d["devops"].slack_status = "invalid"
    d["store"].set_fields("AGENT", agent, {"applying": d["now_ms"]()})  # somebody saves right now: the next look stores it
    assert agent_in_slack(fresh="1")[0] == "ok"
    d["store"].release("AGENT", agent, "applying")
    assert agent_in_slack(fresh="1")[0] == "invalid" and d["store"].get("AGENT", agent)["orders"] == "Be brief."


def test_a_link_made_anew_while_we_ask_keeps_its_own_status(d, monkeypatch):
    agent = start_agent()
    hears(OWNER, connect_channel("C0123ABCD9"))

    def meanwhile(**kw):
        applied = d["store"].get("AGENT", agent)["applied"]
        d["store"].set_fields("AGENT", agent, {"applied": {**applied, "slackLinks": {"C0123ABCD9": {**applied["slackLinks"]["C0123ABCD9"], "associationId": "assoc-new"}}}})
        return {"association": {"associationId": kw["associationId"], "status": "invalid"}}
    monkeypatch.setattr(d["devops"], "get_association", meanwhile)
    assert agent_in_slack(fresh="1")[0] == "ok"
    assert d["store"].get("AGENT", agent)["applied"]["slackLinks"]["C0123ABCD9"]["status"] == "valid"


def test_setup_works_when_aws_does_not_answer_about_slack(d):
    agent = recruit()
    d["devops"].slack_status = "pending-confirmation"
    hears(OWNER, connect_channel("C0123ABCD9"))
    call("PUT", f"/api/agents/{agent['id']}", {"repos": [GAME]})
    d["devops"].fail_on = "get_association"
    assert agent_in_slack()[0] == "pending-confirmation"
    assert d["store"].get("AGENT", agent["id"])["applying"] == 0
    d["devops"].fail_on, d["devops"].slack_status = None, "invalid"
    assert agent_in_slack()[0] == "invalid"


def test_a_channel_of_a_project_that_fails_is_said_once_setup_was_finished(d):
    call("POST", "/api/repos", {"name": GAME})
    oncall, shop = connect_channel("C0123ABCD9", "#oncall"), connect_channel("C0123ABCD8", "#shop")
    arrived(oncall)
    arrived(shop)
    hears(NOTIFY, oncall)
    hears(OWNER, shop)
    assert steps()["messages"]["proof"] == "#oncall and 1 more"
    failing(f"{notify.SLACK}:{shop}", now() + 5)
    step = steps()["messages"]
    assert (step["state"], step["proof"]) == ("done", "#oncall")  # on the way one that works is enough
    cases.save("SETTING", "setup", {"readyAt": now()}, "x", "x")
    step = steps()["messages"]
    assert step["state"] == "problem" and "could not be sent" in step["help"]
    hears(NOTIFY, oncall, shop)  # used twice, and said once
    assert [x["id"] for x in steps()["messages"]["details"]].count(shop) == 1


def test_a_missing_alert_address_and_what_did_not_arrive_are_said(d, monkeypatch):
    assert arrived(connect_channel("C0123ABCD9"), yes=False)[1]["causes"][0].startswith("@Amazon Q is not in the channel")
    assert steps()["messages"]["state"] == "todo"
    monkeypatch.setenv("ALERT_EMAILS_SET", "false")
    step = steps()["messages"]
    assert any("ALERT_EMAILS=" in t["text"] for t in step["adminText"]) and "address" in step["details"][1]["plain"]


# --- what is optional ------------------------------------------------------------------------

def test_servicenow_turns_green_step_by_step(full, monkeypatch):  # noqa: F811
    from test_crew_desk import GROUP
    assert steps()["servicenow"]["state"] == "todo"
    cases.db().transact([{"update": ("SETTING", "poll"), "set": {"lastError": "ServiceNow is not connected.", "lastGoodPoll": 0}}])
    assert call("PUT", "/api/servicenow", SIGN_IN)[1]["lastError"] == ""  # that was before the sign-in
    call("PUT", "/api/servicenow", {"groups": [GROUP]})
    assert "Say which project" in steps()["servicenow"]["help"]
    call("PUT", "/api/servicenow", {"routes": [{"kind": "group", **GROUP, "repo": SHOP}]})
    first = steps()["servicenow"]
    assert first["state"] == "waiting" and "on its way" in first["help"]  # not "no tickets were read"
    cases.db().transact([{"update": ("SETTING", "servicenow"), "set": {"connectedAt": now() - 3600}}])
    assert "No tickets were read" in steps()["servicenow"]["help"]
    cases.db().transact([{"update": ("SETTING", "poll"), "set": {"lastGoodPoll": now(), "lastError": ""}}])
    assert steps()["servicenow"]["state"] == "done"
    cases.db().transact([{"update": ("SETTING", "poll"), "set": {"lastError": "ServiceNow did not answer."}}])
    assert (steps()["servicenow"]["state"], steps()["servicenow"]["help"]) == ("problem", "ServiceNow did not answer.")
    monkeypatch.setenv("SERVICENOW_MODE", "off")
    assert steps()["servicenow"]["state"] == "todo" and "SERVICENOW_MODE=read" in steps()["servicenow"]["adminText"][0]["text"]


def test_a_new_servicenow_sign_in_is_not_ticked_before_it_was_used(full):  # noqa: F811
    from test_crew_desk import GROUP
    call("PUT", "/api/servicenow", SIGN_IN)
    call("PUT", "/api/servicenow", {"groups": [GROUP]})
    call("PUT", "/api/servicenow", {"routes": [{"kind": "group", **GROUP, "repo": SHOP}]})
    cases.db().transact([{"update": ("SETTING", "poll"), "set": {"lastGoodPoll": now() - 5, "lastError": ""}}])
    call("PUT", "/api/servicenow", {**SIGN_IN, "clientSecret": "wrong"})
    step = steps()["servicenow"]
    assert step["state"] == "waiting" and "on its way" in step["help"]
    assert (step["details"][0]["ok"], step["details"][0]["plain"]) == (None, "The sign-in is saved")


def test_setup_shows_a_key_or_secret_it_cannot_read(d, monkeypatch):
    assert "CODE_FIXES_ENABLED=true" in steps()["code-fixes"]["adminText"][0]["text"]
    monkeypatch.setenv("CODE_FIXES", "true")
    assert (steps()["code-fixes"]["state"], "missing" in steps()["code-fixes"]["help"]) == ("todo", True)
    d["secrets"].secrets[os.environ["GITHUB_SECRET_ARN"]] = {"value": "ghp_just_the_token", "tags": []}
    assert steps()["code-fixes"]["state"] == "problem" and "not in the form" in steps()["code-fixes"]["help"]
    d["secrets"].fail = True
    assert steps()["code-fixes"]["state"] == steps()["servicenow"]["state"] == "problem"
    [message] = steps()["servicenow"]["adminText"]
    assert message["who"] == "admin" and "ServiceNow sign-in" in message["text"]


def test_one_finished_check_of_the_alarms_is_enough(d, monkeypatch):
    call("POST", "/api/alarms/check")
    proof = steps()["alarms"]["proof"]
    assert steps()["alarms"]["state"] == "done" and steps()["alarms"]["help"] == ""
    monkeypatch.setitem(d, "invoke", lambda payload: None)
    call("POST", "/api/alarms/check")
    step = steps()["alarms"]
    assert (step["state"], step["proof"]) == ("done", proof) and "again" in step["help"]
    cases.db().transact([{"update": ("SETTING", "alarm-check"), "set": {"state": "failed"}}])
    step = steps()["alarms"]
    assert (step["state"], step["proof"]) == ("done", proof) and "did not finish" in step["help"]
    call("POST", "/api/alarms/check")  # after one that failed, too
    assert steps()["alarms"]["state"] == "done"


def test_an_alarm_check_that_runs_or_failed_is_not_done(d, monkeypatch):
    monkeypatch.setitem(d, "invoke", lambda payload: None)
    call("POST", "/api/alarms/check")
    assert steps()["alarms"]["state"] == "waiting"
    cases.db().transact([{"update": ("SETTING", "alarm-check"), "set": {"state": "failed"}}])
    assert steps()["alarms"]["state"] == "problem"


# --- try it ----------------------------------------------------------------------------------

def test_a_test_needs_an_agent_and_room_for_an_investigation(d, monkeypatch):
    assert start_test("nope")[0] == 404
    recruit()
    assert start_test()[0] == 409 and "no agent" in start_test()[1]["error"]
    call("PUT", f"/api/agents/{get('/api/board')['agents'][0]['id']}", {"repos": [GAME]})
    call("PUT", "/api/pause", {"on": True})
    assert start_test()[0] == 409 and "paused" in start_test()[1]["error"]
    call("PUT", "/api/pause", {"on": False})
    monkeypatch.setenv("MAX_INVESTIGATIONS_PER_DAY", "1")
    case, _ = cases.open_alarm(alarm("leaderboard-queue-age", now()), 60)
    cases.reserve(case["sk"], 1)
    assert start_test()[0] == 409 and "limit" in start_test()[1]["error"]
    monkeypatch.setenv("MAX_INVESTIGATIONS_PER_DAY", "2")
    status, body, _ = start_test()
    assert status == 202 and cases.CASE_ID.fullmatch(body["caseId"])


def test_one_test_at_a_time_and_a_new_one_after_ten_minutes(d, monkeypatch):
    start_agent()
    first = start_test()[1]["caseId"]
    assert start_test()[1]["caseId"] == first and len([line for line in lines() if "test case" in line]) == 1
    clock = {"ms": d["now_ms"]()}
    monkeypatch.setitem(d, "now_ms", lambda: clock["ms"])
    cases.update(first, {"taskId": "task-1"})
    cases.hand_over(first, "test-done")
    assert start_test()[1] == {"caseId": first, "againIn": 10}  # so that the page can say when
    clock["ms"] += 11 * 60_000
    assert start_test()[1]["caseId"] != first


def test_a_test_that_never_reached_the_agent_can_be_tried_again_at_once(d, monkeypatch):
    start_agent()
    first = start_test()[1]["caseId"]
    cases.hand_over(first, "could-not-start")
    assert steps()["try"]["state"] == "problem" and "could not start" in steps()["try"]["help"]
    clock = d["now_ms"]() + 1000
    monkeypatch.setitem(d, "now_ms", lambda: clock)
    assert start_test()[1]["caseId"] != first


def test_a_test_is_not_an_alarm_and_not_in_the_numbers(d):
    start_agent()
    before = get("/api/cases/summary")["total"]
    case_id = start_test()[1]["caseId"]
    d["now_ms"] = lambda real=d["now_ms"]: real() + 600_000
    assert get("/api/cases/summary")["total"] == before
    alarms = get("/api/alarms")
    assert not any("setup-test" in str(alarms[part]) for part in ("needsProject", "ignored", "decided"))
    assert steps()["try"]["data"]["lastRealAlarmAt"] == 0
    case = get(f"/api/cases/{case_id}")
    assert case["title"].startswith("Test: ") and case["test"] is True


def test_a_real_case_that_went_all_the_way_is_proof_too(full):  # noqa: F811
    step = steps()["try"]
    assert step["state"] == "done" and step["data"]["caseId"] == "" and step["data"]["lastRealAlarmAt"] > 0


def test_a_message_that_reached_nobody_is_said(d):
    start_agent()
    case_id = start_test()[1]["caseId"]
    cases.update(case_id, {"taskId": "task-1", "delivery": "failed"})
    assert steps()["try"]["state"] == "problem" and "could not reach your team" in steps()["try"]["help"]


def test_after_a_repair_a_test_nobody_heard_can_be_started_again_at_once(d, monkeypatch):
    clock = {"ms": d["now_ms"]()}
    monkeypatch.setitem(d, "now_ms", lambda: clock["ms"])
    start_agent()
    first = start_test()[1]["caseId"]
    cases.move(first, (cases.NEW,), cases.INVESTIGATING, {"taskId": "task-1", "delivery": "failed"})
    assert steps()["try"]["state"] == "problem" and steps()["try"]["data"]["lost"] == "messages"
    clock["ms"] += 1000
    status, body, _ = start_test()
    assert status == 202 and body["caseId"] != first and steps()["try"]["state"] == "waiting"
    cases.hand_over(body["caseId"], "test-done")
    cases.update(body["caseId"], {"delivery": "failed"})
    clock["ms"] += 1000
    assert start_test()[0] == 202


def run_desk(d, desk=None):
    """The desk works for a minute. Which places got a message about a case since it began?"""
    desk = desk or crew_samples.DevDesk(d)
    desk.messages = []
    for second in range(0, 60, 5):
        desk.tick(now() + second)
    return {m["to"] for m in desk.messages if m["about"]}


def test_a_message_to_a_channel_that_nobody_reads_is_no_proof(d):
    start_agent()
    call("POST", "/api/alarms/check")
    oncall = connect_channel("C0123ABCD9", "#oncall")
    arrived(oncall, yes=False)
    arrived()
    step = steps()["messages"]  # AWS takes what we send to #oncall, so e-mail never gets it
    assert step["state"] == "todo" and "Messages go to #oncall and not by e-mail." in step["help"]
    case_id, desk = start_test()[1]["caseId"], crew_samples.DevDesk(d)
    assert run_desk(d, desk) == {f"slack-default:{oncall}"}
    step = steps()["try"]
    assert (step["state"], step["data"]["told"], step["data"]["lost"]) == ("problem", False, "messages") and "nobody has said" in step["help"]
    assert get("/api/setup")["readyAt"] == 0 and "sentTo" not in get(f"/api/cases/{case_id}")

    call("DELETE", f"/api/channels/{oncall}")  # "Do not use this channel"
    assert (steps()["messages"]["state"], steps()["messages"]["proof"]) == ("done", "E-mail") and steps()["try"]["state"] == "problem"
    d["now_ms"] = lambda real=d["now_ms"]: real() + 2000
    assert start_test()[0] == 202
    assert run_desk(d, desk) == {"email"}
    assert steps()["try"]["state"] == "done" and get("/api/setup")["readyAt"] > 0


def test_a_channel_that_is_confirmed_after_the_test_makes_it_count(d):
    start_agent()
    shop = connect_channel("C0456EFGH1", default=False)
    hears(OWNER, shop)
    arrived()
    start_test()
    run_desk(d)
    assert steps()["try"]["data"]["lost"] == "messages" and "nobody has said" in steps()["try"]["help"]
    arrived(shop)
    assert steps()["try"]["state"] == "done"


def test_a_test_is_done_only_when_its_answer_was_heard(d):
    start_agent()
    arrived()
    start_test()
    desk = crew_samples.DevDesk(d)
    desk.tick(now())
    desk.tick(now() + 1)
    step = steps()["try"]
    assert (step["state"], step["data"]["told"]) == ("waiting", True) and "is looking" in step["help"]
    cases.hand_over(step["data"]["caseId"], "could-not-start")  # e.g. AWS stopped it
    assert steps()["try"]["state"] == "problem" and steps()["try"]["help"].startswith("The test stopped.") and not cases.setting("setup").get("triedAt")


def test_two_presses_at_once_start_one_test(d, monkeypatch):
    start_agent()
    clock = {"ms": d["now_ms"]()}
    monkeypatch.setitem(d, "now_ms", lambda: clock["ms"])
    real, second = cases.open_alarm, []

    def slowly(*args):
        if not second:
            second.append(None)
            clock["ms"] += 1000
            second.append(start_test())
        return real(*args)
    monkeypatch.setattr(cases, "open_alarm", slowly)
    status, body, _ = start_test()
    assert status == 202 and second[1][0] == 409 and "just now" in second[1][1]["error"]
    assert [c["sk"] for c in cases.db().query("CASE")] == [body["caseId"]]
    assert start_test()[1] == {"caseId": body["caseId"], "againIn": 0}  # it runs


def test_a_test_that_could_not_be_made_holds_up_nobody_for_long(d, monkeypatch):
    start_agent()
    clock = {"ms": d["now_ms"]()}
    monkeypatch.setitem(d, "now_ms", lambda: clock["ms"])
    with monkeypatch.context() as m:
        m.setattr(cases, "open_alarm", lambda *a: (_ for _ in ()).throw(cases.Busy("x")))
        assert start_test()[0] == 503
    assert start_test()[0] == 409 and steps()["try"]["state"] == "todo"
    clock["ms"] += 61_000
    assert start_test()[0] == 202


def test_no_link_or_secret_reaches_the_history(new):
    connect_channel("https://acme.slack.com/archives/C0123ABCD9/p17?thread_ts=17", slackTeamId="T0NEWTEAM1")
    call("PUT", "/api/servicenow", SIGN_IN)
    assert not any(word in str(get("/api/history")) for word in ("acme.slack.com", SIGN_IN["clientSecret"]))


def test_slack_messages_keep_going_to_the_same_topic(new):
    assert slack.topic_arn("C0123ABCD9").endswith(":acme-pilot-slack-C0123ABCD9")


# --- Help looks at the same path ---------------------------------------------------------------

def test_help_sees_the_path_as_the_screen_does_and_stores_nothing(d):  # noqa: F811
    d["devops"].slack_status = "pending-confirmation"
    start_agent()
    assert hears(OWNER, connect_channel("C0123ABCD9"))["agentSlack"] == "waiting"
    db().transact([{"update": ("SETTING", "setup"), "set": {"skipped": {"servicenow": now()}}}])
    before, calls = copy.deepcopy(d["store"].items), len(d["devops"].calls)
    good, text = assistant_places.look(desk_routes.Request({}, "ops@example.com", d), "setup", "")
    assert good and d["store"].items == before and len(d["devops"].calls) == calls
    seen = json.loads(text.split("\n", 1)[1].rsplit("\n", 1)[0])
    shown = get("/api/setup")
    assert [(s["id"], s["state"]) for s in seen["steps"]] == [(s["id"], s["state"]) for s in shown["steps"]]
    assert seen["current"] == shown["current"] and seen["help"] == shown["help"]
    assert seen["steps"][4]["title"] == "Where your team hears it" and "data" not in seen["steps"][4]
    d["devops"].slack_status = "valid"  # the screen itself asks AWS, and keeps the answer
    assert steps()["messages"]["details"][-1]["ok"] is True and d["store"].items != before


def test_help_does_not_say_that_setup_was_finished_for_the_screen(d, monkeypatch):  # noqa: F811
    done = {name: lambda req, row: setup_path._step("done", ["you"]) for name in setup_path.LOOKS}
    monkeypatch.setattr(setup_path, "LOOKS", done)
    req = desk_routes.Request({}, "ops@example.com", d, reads_only=True)
    assert setup_path.view(req)["readyAt"] == 0 and not cases.setting("setup").get("readyAt")
    assert get("/api/setup")["readyAt"] > 0  # the person sees it, and it is kept


def test_every_chosen_group_needs_a_project(full):  # noqa: F811
    from test_crew_desk import GROUP
    other = {"sysId": "b2" * 16, "name": "Payments"}
    detail = lambda: next(x for x in steps()["servicenow"]["details"] if x["id"] == "projects")  # noqa: E731
    call("PUT", "/api/servicenow", SIGN_IN)
    call("PUT", "/api/servicenow", {"groups": [GROUP, other]})
    assert detail()["plain"] == "Say which project the tickets of a group belong to."
    rules = [{"kind": "group", **GROUP, "repo": SHOP}]
    call("PUT", "/api/servicenow", {"routes": rules})
    assert (detail()["ok"], detail()["plain"]) == (None, "Say which project the tickets of Payments belong to.")
    service = {"kind": "service", "sysId": "c3" * 16, "name": "Checkout", "repo": SHOP}
    for more in (service, {"kind": "group", **other, "repo": SHOP}):  # a service can place any ticket
        call("PUT", "/api/servicenow", {"routes": [*rules, more]})
        assert detail()["ok"] is True


def test_a_key_github_refuses_is_a_problem_and_a_busy_github_is_not(d, monkeypatch):  # noqa: F811
    from devops_agent_lambdas.crew import github
    monkeypatch.setenv("CODE_FIXES", "true")
    d["secrets"].secrets[os.environ["GITHUB_SECRET_ARN"]] = {"value": '{"token": "x"}', "tags": []}
    asked = []

    def answers(error):
        def http(method, url, token="", body=None):
            asked.append(url)
            if token:
                raise error
            return crew_dev.fake_github(method, url, token, body)
        app._GITHUB.clear()
        d["github_call"] = http
        return steps()["code-fixes"]
    step = answers(github.GitHubError("GitHub answered 401", 401))
    assert step["state"] == "problem" and step["help"].startswith("GitHub refuses the key for code fixes.") and "Secrets Manager" in step["adminText"][0]["text"]
    assert any(url.endswith("/rate_limit") for url in asked)
    assert answers(github.GitHubError("GitHub is busy", 403, busy=True))["state"] == "done"
    assert answers(github.GitHubError("GitHub could not be reached"))["state"] == "done"
    d["github_call"] = crew_dev.fake_github
    app._GITHUB.clear()
    assert steps()["code-fixes"]["state"] == "done"
