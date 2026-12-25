"""Many Slack and Teams channels: rows made from the old fields, who hears what, and the agent's own Slack links."""

import json

import pytest
from botocore.exceptions import ClientError

from devops_agent_lambdas import cases, channels, desk, notify, slack, teams
from devops_agent_lambdas.crew import app
from memory_db import db  # noqa: F401 - the db fixture
from test_crew import call, d, recruit  # noqa: F401 - d is a fixture
from test_crew_desk import GAME, NOTIFY, OWNER, PLATFORM, TEAMS_LINK, get, lines, now

A, B, C = "C0123ABCD1", "C0123ABCD2", "C0123ABCD3"
SA, SB, SC = (channels.slack_id(c) for c in (A, B, C))
WHO, WHO2 = "U0456EFGH7", "U0456EFGH8"


def connect(address, name="", **more):
    """The channel's id, and the whole answer."""
    status, body, _ = call("POST", "/api/channels", {"kind": "slack", "address": address, "name": name, **more})
    assert status in (200, 201), body
    return body["channel"]["id"], body


def connect_teams(name="Ops", link=TEAMS_LINK, **more):
    status, body, _ = call("POST", "/api/channels", {"kind": "teams", "address": link, "name": name, **more})
    assert status == 201, body
    return body["channel"]["id"]


def by_id():
    return {c["id"]: c for c in get("/api/channels")["channels"]}


# --- rows from before there could be several --------------------------------------------------------

def old_rows():
    store = {"channelsConfirmedAt": {"slack": 1000}, "channelsSetAt": {"slack": 900_000}}
    cases.save("REPO", GAME, {"name": GAME, "slackChannel": A, "slackMention": WHO, "teamsLabel": "Game ops", **store}, "x", "x")
    cases.save("REPO", PLATFORM, {"name": PLATFORM, "slackChannel": A}, "x", "x")
    cases.save("SETTING", "notify", {"slackChannel": B, "teamsLabel": "Everyone", "channelsConfirmedAt": {"teams": 2000}}, "x", "x")


def test_old_fields_become_channels_and_a_second_time_changes_nothing(db):  # noqa: F811
    old_rows()
    before = channels.of(db.get("REPO", GAME), GAME)
    game, everyone = channels.teams_id(GAME), channels.teams_id("default")
    assert [c["id"] for c in before] == [SA, game] and [c["mention"] for c in before] == [WHO, ""]
    assert channels.secret_name("acme", game) == teams.secret_name("acme", GAME)  # the link stays where it is
    assert channels.secret_name("acme", everyone) == teams.secret_name("acme", "default")
    rows = channels.adopt()
    assert set(rows) == {SA, SB, game, everyone}
    assert rows[SA]["confirmedAt"] == 1000 and rows[everyone]["confirmedAt"] == 2000 and rows[SB]["confirmedAt"] == 0
    assert rows[game]["name"] == "Game ops"
    stored = json.dumps(sorted(map(str, db.items.items())))
    assert set(channels.adopt()) == set(rows) and json.dumps(sorted(map(str, db.items.items()))) == stored
    assert "slackChannel" in db.get("REPO", GAME)  # only a change of its channels rewrites a row


def test_a_channel_another_request_adopted_first_is_kept(db):  # noqa: F811
    old_rows()
    db.before_write.append(lambda: db.transact([{"put": {"pk": "CHANNEL", "sk": SA, "kind": "slack", "name": "#first", "slackChannel": A, "confirmedAt": 7}}]))
    assert channels.adopt()[SA]["name"] == "#first"


def test_the_first_change_of_a_row_removes_its_old_fields(d):  # noqa: F811
    recruit(repos=(GAME,))
    cases.save("REPO", GAME, {"slackChannel": A, "slackMention": WHO, "teamsLabel": "Game ops", "channelsConfirmedAt": {"slack": 5}, "channelsSetAt": {}}, "x", "x")
    assert call("PUT", OWNER, {"mentions": {SA: WHO2}})[0] == 200
    row = d["store"].get("REPO", GAME)
    assert row["channels"] == [SA, channels.teams_id(GAME)] and row["mentions"] == {SA: WHO2}
    assert not set(channels.OLD_FIELDS) & set(row)


# --- connecting ------------------------------------------------------------------------------------

def test_the_first_channel_is_for_everything_and_a_test_goes_out_at_once(d):  # noqa: F811
    i, body = connect(f"https://app.slack.com/client/T0DEVTEAM1/{A}", "#platform")
    assert i == SA and body["tested"] is True and body["problem"] == ""
    assert body["channel"]["default"] is True and body["channel"]["name"] == "#platform" and body["channel"]["confirmedAt"] == 0
    assert "Test: this is how a message looks. Nothing is wrong." in json.dumps(d["devops"].slack_messages[0][1])
    second, body = connect(B, "#shop")
    assert body["channel"]["default"] is False and get("/api/channels")["defaults"] == [SA]
    assert call("POST", f"/api/channels/{SA}/confirm", {})[1]["channel"]["confirmedAt"]
    assert get("/api/channels")["email"].keys() == {"set", "confirmedAt", "problem", "always"}


def test_the_same_slack_channel_again_is_the_same_channel(d):  # noqa: F811
    connect(A)
    status, body, _ = call("POST", "/api/channels", {"kind": "slack", "address": A, "name": "#platform"})
    assert status == 200 and body["channel"]["name"] == "#platform" and len(by_id()) == 1


@pytest.mark.parametrize("address,words", [
    ("D0123ABCD1", "This is a direct message. Open a channel."), ("#general", "This is not a Slack channel"), ("", "This is not a Slack channel")])
def test_what_is_not_a_channel_is_refused(d, address, words):  # noqa: F811
    status, body, _ = call("POST", "/api/channels", {"kind": "slack", "address": address})
    assert status == 400 and words in body["error"] and not d["store"].list("CHANNEL")


def test_the_workspace_is_asked_for_once(d, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SLACK_TEAM_ID", "")
    link = f"https://acme.slack.com/archives/{A}/p123"
    status, body, _ = call("POST", "/api/channels", {"kind": "slack", "address": link})
    assert (status, body["code"]) == (400, "need-team")
    assert call("POST", "/api/channels", {"kind": "slack", "address": link, "slackTeamId": "acme"})[0] == 400
    connect(link, slackTeamId="t0devteam1")
    assert get("/api/channels")["slackTeamId"] == "T0DEVTEAM1" and get("/api/board")["slack"]["connected"]
    connect(B)
    assert call("POST", f"/api/channels/{SA}/confirm", {"arrived": True})[0] == 200  # from now on the workspace is right
    status, body, _ = call("POST", "/api/channels", {"kind": "slack", "address": f"https://app.slack.com/client/T0OTHER001/{C}"})
    assert status == 409 and "One crew room works with one workspace" in body["error"]


def test_a_test_that_fails_says_why_and_leaves_the_channel_unconfirmed(d):  # noqa: F811
    def broken(*_):
        raise notify.NotDelivered("Slack is asleep.")
    d["slack_publish"] = broken
    i, body = connect(A)
    assert body["tested"] is False and body["problem"] == "Slack is asleep." and body["channel"]["confirmedAt"] == 0
    assert call("POST", f"/api/channels/{i}/confirm", {})[0] == 409
    assert call("POST", f"/api/channels/{i}/test")[1] == {"sent": False, "problem": "Slack is asleep."}


def test_two_teams_channels_have_two_links_and_no_answer_shows_them(d):  # noqa: F811
    one, two = connect_teams("Ops"), connect_teams("Shop", TEAMS_LINK.replace("abc", "def"))
    names = {channels.secret_name("acme-pilot", i) for i in (one, two)}
    assert names <= set(d["secrets"].secrets) and len(names) == 2
    assert [p[0] for p in d["teams"]().posts] == [TEAMS_LINK, TEAMS_LINK.replace("abc", "def")]
    assert "topsecret" not in json.dumps([get("/api/channels"), get("/api/history"), d["store"].list("CHANNEL")])
    assert call("POST", "/api/channels", {"kind": "teams", "address": "https://example.com/x"})[0] == 400


def test_a_teams_link_is_deleted_when_its_row_cannot_be_written(d, monkeypatch):  # noqa: F811
    connect(A)
    real, before = cases.db().transact, set(d["secrets"].secrets)

    def fails(ops):
        if any((op.get("put") or {}).get("pk") == "CHANNEL" for op in ops):
            raise ClientError({"Error": {"Code": "InternalServerError", "Message": "no"}}, "TransactWriteItems")
        return real(ops)
    monkeypatch.setattr(cases.db(), "transact", fails)
    assert call("POST", "/api/channels", {"kind": "teams", "address": TEAMS_LINK})[0] >= 500
    assert set(d["secrets"].secrets) == before


def test_a_name_can_be_changed_and_is_never_empty(d):  # noqa: F811
    i, _ = connect(A)
    assert call("PUT", f"/api/channels/{i}", {"name": "#ops"})[1]["channel"]["name"] == "#ops"
    assert call("PUT", f"/api/channels/{i}", {"name": " "})[0] == 400
    assert call("PUT", f"/api/channels/{SC}", {"name": "x"})[0] == 404


def test_no_it_did_not_arrive_gives_the_causes_and_switches_the_email_on(d):  # noqa: F811
    i, _ = connect(A)
    call("POST", f"/api/channels/{i}/confirm", {"arrived": True})
    assert call("PUT", NOTIFY, {"alwaysEmail": False})[1]["alwaysEmail"] is False
    body = call("POST", f"/api/channels/{i}/confirm", {"arrived": False})[1]
    assert body["channel"]["confirmedAt"] == 0 and any("@Amazon Q" in cause for cause in body["causes"])
    assert get(NOTIFY)["alwaysEmail"] is True


# --- who hears what --------------------------------------------------------------------------------

def test_a_project_and_everything_else_take_lists(d):  # noqa: F811
    recruit(repos=(GAME,))
    for channel in (A, B, C):
        connect(channel)
    assert call("PUT", OWNER, {"channels": [SB, SC], "mentions": {SB: WHO}})[0] == 200
    call("PUT", NOTIFY, {"channels": [SA, SB], "mentions": {SA: WHO2}})
    repo = get("/api/board")["repos"][0]
    assert [c["id"] for c in repo["channels"]] == [SB, SC] and repo["mentions"] == {SB: WHO}
    shown = by_id()
    assert shown[SB]["usedBy"] == [GAME] and shown[SB]["default"] and shown[SB]["mentions"] == {GAME: WHO}
    assert shown[SA]["mentions"] == {"": WHO2}
    call("PUT", OWNER, {"channels": [SC]})  # the person goes with the channel
    assert d["store"].get("REPO", GAME)["mentions"] == {}
    assert not any("slack-C" in str(line["new"]) for line in get("/api/history")["lines"])  # names, not ids


@pytest.mark.parametrize("body", [
    {"channels": "x"}, {"channels": [SC]}, {"channels": [1]}, {"mentions": []}, {"mentions": {SA: "bob"}}, {"mentions": {SC: WHO}},
    {"channels": [], "mentions": {SA: WHO}}, {"channels": [SA], "slackChannel": A}])
def test_a_wrong_list_changes_nothing(d, body):  # noqa: F811
    recruit(repos=(GAME,))
    connect(A)
    call("PUT", OWNER, {"channels": [SA]})
    before = d["store"].get("REPO", GAME)
    assert call("PUT", OWNER, body)[0] == 400
    assert d["store"].get("REPO", GAME) == before


def test_at_most_ten_channels(d):  # noqa: F811
    recruit(repos=(GAME,))
    many = [connect(f"C0123ABC{n:02d}")[0] for n in range(11)]
    assert call("PUT", OWNER, {"channels": many})[0] == 400
    assert call("PUT", OWNER, {"channels": many[:10]})[0] == 200
    status, _, _ = call("POST", "/api/channels", {"kind": "slack", "address": "C0123ABC99", "repo": GAME})
    assert status == 409 and "slack-C0123ABC99" not in by_id()


def test_two_people_changing_a_list_at_once_lose_nothing(d):  # noqa: F811
    recruit(repos=(GAME,))
    connect(A), connect(B)
    cases.db().before_write.append(lambda: call("PUT", OWNER, {"channels": [SA]}))
    status, _, _ = call("POST", "/api/channels", {"kind": "slack", "address": B, "repo": GAME})
    assert status == 200 and set(d["store"].get("REPO", GAME)["channels"]) >= {SB}


def test_the_agents_dialog_stores_channels_on_its_project(d):  # noqa: F811
    agent = recruit(repos=(GAME,))
    connect(A), connect(B)
    path = f"/api/agents/{agent['id']}"
    assert call("PUT", path, {"channels": [SA]})[0] == 400  # no project yet
    assert call("PUT", path, {"repos": [GAME], "channels": [SA, SB], "mentions": {SA: WHO}})[0] in (200, 202)
    assert d["store"].get("REPO", GAME)["channels"] == [SA, SB]
    stored = d["store"].get("AGENT", agent["id"])
    assert set(stored["applied"]["slackLinks"]) == {A, B} and "channels" not in stored
    before = d["store"].get("REPO", GAME)
    assert call("PUT", path, {"channels": [SC]})[0] == 400
    assert call("PUT", path, {"channels": [], "revision": stored["revision"] - 1})[0] == 409
    assert call("PUT", path, {"repos": [GAME]})[0] in (200, 202)  # left out: they stay
    assert d["store"].get("REPO", GAME) == before


def test_a_save_that_does_not_know_a_colleagues_channel_is_refused(d):  # noqa: F811
    agent = recruit(repos=(GAME,))
    connect(A), connect(B), connect(C)
    path = f"/api/agents/{agent['id']}"
    row = lambda: next(r for r in call("GET", "/api/board")[1]["repos"] if r["name"] == GAME)  # noqa: E731
    lists = lambda: {"channels": [c["id"] for c in row()["channels"]], "mentions": row()["mentions"]}  # noqa: E731
    assert call("PUT", path, {"repos": [GAME], "channels": [SA], "mentions": {SA: WHO}, "heard": lists()})[0] in (200, 202)
    seen = lists()
    assert call("PUT", OWNER, {"channels": [SA, SC]})[0] == 200  # a colleague
    status, body, _ = call("PUT", path, {"channels": [SA, SB], "mentions": {SA: WHO}, "heard": seen})
    assert status == 409 and f"Who hears about {GAME} was changed while you were editing." in body["error"]
    assert lists()["channels"] == [SA, SC] and not d["store"].get("AGENT", agent["id"])["applying"]
    assert call("PUT", path, {"channels": [SA, SC, SB], "mentions": {SA: WHO}, "heard": lists()})[0] in (200, 202)
    # The same list once more, for example after a save whose answer was lost: nothing to refuse.
    assert call("PUT", path, {"channels": [SA, SC, SB], "mentions": {SA: WHO}, "heard": seen})[0] in (200, 202)


# --- removing --------------------------------------------------------------------------------------

def test_a_removed_channel_is_off_every_project_and_removing_twice_is_fine(d):  # noqa: F811
    recruit(repos=(GAME,))
    connect(A)
    ops = connect_teams()
    call("PUT", OWNER, {"channels": [SA, ops]})
    call("PUT", NOTIFY, {"channels": [SA, ops]})
    assert call("DELETE", f"/api/channels/{ops}")[1] == {"ok": True}
    assert d["store"].get("REPO", GAME)["channels"] == [SA] and get("/api/channels")["defaults"] == [SA]
    assert channels.secret_name("acme-pilot", ops) not in d["secrets"].secrets
    assert call("DELETE", f"/api/channels/{ops}")[0] == 200
    assert call("DELETE", f"/api/channels/{SC}")[0] == 404
    assert "removed Ops in Teams" in lines()


def test_the_very_last_channel_leaves_the_email(d):  # noqa: F811
    connect(A)
    call("POST", f"/api/channels/{SA}/confirm", {})
    call("PUT", NOTIFY, {"alwaysEmail": False})
    call("DELETE", f"/api/channels/{SA}")
    assert notify.default_targets() == [notify.EMAIL] and get(NOTIFY)["alwaysEmail"] is True


def test_a_removed_project_leaves_shared_channels_alone(d):  # noqa: F811
    recruit(repos=(GAME,))
    connect(A)
    ops = connect_teams()
    call("PUT", OWNER, {"channels": [SA, ops]})
    agent = d["store"].get("REPO", GAME)["agent"] if d["store"].get("REPO", GAME).get("agent") else ""
    assert not agent and call("DELETE", f"/api/repos/{GAME}")[0] == 200
    assert set(by_id()) == {SA, ops} and channels.secret_name("acme-pilot", ops) in d["secrets"].secrets


# --- messages --------------------------------------------------------------------------------------

@pytest.fixture
def chat(d, monkeypatch):  # noqa: F811
    """What reaches Slack and Teams through the desk. fails: channel ids that refuse."""
    out = type("Chat", (), {"got": [], "fails": set()})()

    def publish(channel, body):
        if channel in out.fails:
            raise notify.NotDelivered("It refused.")
        out.got.append((channel, json.dumps(body)))
    monkeypatch.setattr(slack, "publish", publish)
    monkeypatch.setattr(slack, "client", lambda name: d["secrets"])
    monkeypatch.setattr(teams, "post", lambda url, card: out.got.append((url, json.dumps(card))))
    monkeypatch.setattr(cases, "_pause_between", lambda turn: None)
    out.where = lambda: [w for w, _ in out.got]
    recruit(repos=(GAME,))
    out.d = d
    return out


NOTE = {"note": notify.note("found", notify.NEEDS_YOU, "The disk is full.", todo=["Look at it."])}


def queue(case_note=None, name="storefront-checkout-latency"):
    """A case of GAME and one message about it, without the jobs that start the agent."""
    from crew_samples import alarm
    case, _ = cases.open_alarm(alarm(name, now() - 60), 60)
    cases.db().transact([{"update": ("CASE", case["sk"]), "set": {"repo": GAME}}] if cases.db().get("CASE", case["sk"]) else [])
    cases.db().items = {k: v for k, v in cases.db().items.items() if k[0] != "JOB"}
    case = {**cases.get(case["sk"]), "repo": GAME}
    ops = cases._queue(case, case_note or NOTE["note"], now())
    cases.db().transact(ops)
    return case["sk"]


def jobs():
    return cases.db().query("JOB")


def deliver(rounds=1):
    for _ in range(rounds):
        for job in jobs():
            cases.db().transact([{"update": ("JOB", job["sk"]), "set": {"dueAt": 0, "leaseUntil": 0}}])
        for job in jobs():
            desk.run(job["sk"])


def test_every_channel_gets_a_message_once_and_one_that_fails_holds_up_no_other(chat):
    connect(A, "#a"), connect(B, "#b"), connect(C, "#c")
    call("PUT", OWNER, {"channels": [SA, SB], "mentions": {SA: WHO}})
    call("PUT", NOTIFY, {"channels": [SB, SC], "mentions": {SC: WHO2}, "alwaysEmail": True})
    chat.fails.add(A)
    chat.fails.add(B)
    case = queue()
    assert {j["target"] for j in jobs()} == {f"slack:{SA}", f"slack:{SB}", notify.EMAIL}
    chat.fails.discard(B)
    deliver(2)
    assert chat.where().count(B) == 1 and WHO not in str([b for w, b in chat.got if w == B])
    deliver(3)
    assert chat.where().count(C) == 1 and chat.where().count(B) == 1  # B had it: only the other default one
    assert any(WHO2 in body for where, body in chat.got if where == C)
    deliver(12)
    assert chat.where().count(C) == 1 and chat.where().count(B) == 1 and not [j for j in jobs() if j["target"].endswith(SA)]
    assert any("Could not send to #a in Slack: It refused." in line["text"] for line in cases.get(case)["timeline"])
    shown = by_id()
    assert "It refused" in shown[SA]["problem"] and shown[SB]["problem"] == "" and shown[SB]["lastOkAt"]


def test_two_channels_that_fail_ask_the_default_one_once(chat):
    connect(A), connect(B), connect(C)
    call("PUT", OWNER, {"channels": [SA, SB]})
    call("PUT", NOTIFY, {"channels": [SC]})
    chat.fails |= {A, B}
    queue()
    deliver(6)
    assert chat.where() == [C] and f"could not reach a channel of {GAME}" in chat.got[0][1]


def test_a_channel_that_was_removed_ends_its_messages_quietly(chat):
    connect(A, "#shop-oncall"), connect(B)
    call("PUT", OWNER, {"channels": [SA]})
    case = queue()
    call("DELETE", f"/api/channels/{SA}")
    deliver()
    assert A not in chat.where() and B not in chat.where()
    texts = [line["text"] for line in cases.get(case)["timeline"]]
    assert "Not sent to #shop-oncall: the channel was removed." in texts
    assert not [j for j in jobs() if notify.kind_of(j["target"]) == notify.SLACK]


def test_messages_from_before_the_upgrade_still_arrive(chat):
    connect(A), connect(B)
    call("PUT", OWNER, {"channels": [SB, SA]})
    case = queue()
    for job in jobs():
        cases.db().transact([{"delete": ("JOB", job["sk"])}])
    for target in (notify.SLACK, notify.SLACK_DEFAULT):
        cases.db().transact([cases._job(cases.get(case), "say", f"old-{target}", target, now(), note=NOTE["note"])])
    deliver()
    assert sorted(chat.where()) == [A, B]  # the project's first one, and the default one


def test_what_a_target_says():
    for target, kind, channel, default in (
            ("slack", "slack", "", False), ("slack-default", "slack", "", True), (f"slack:{SA}", "slack", SA, False),
            (f"teams-default:teams-{'a' * 16}", "teams", f"teams-{'a' * 16}", True), ("email", "email", "", False), ("servicenow", "servicenow", "", False)):
        assert (notify.kind_of(target), notify.channel_of(target), notify.is_default(target)) == (kind, channel, default)


# --- the agent's own links ---------------------------------------------------------------------------

def linked(agent):
    return app.deps()["store"].get("AGENT", agent["id"])["applied"]


@pytest.fixture
def started(d):  # noqa: F811
    agent = recruit(repos=(GAME,))
    call("PUT", f"/api/agents/{agent['id']}", {"repos": [GAME]})
    connect(A), connect(B)
    return agent


def test_an_agent_is_linked_to_each_of_its_slack_channels(d, started):  # noqa: F811
    assert call("PUT", OWNER, {"channels": [SA, SB]})[1]["agentSlack"] == "linked"
    applied = linked(started)
    assert set(applied["slackLinks"]) == {A, B} and not applied.get("slackOne")
    assert by_id()[SB]["agentPosts"] == "valid"
    made = len([n for n in d["devops"].names() if n == "associate_service"])
    call("PUT", OWNER, {"channels": [SA, SB], "mentions": {SA: WHO}})
    assert len([n for n in d["devops"].names() if n == "associate_service"]) == made
    call("PUT", OWNER, {"channels": [SB]})
    assert set(linked(started)["slackLinks"]) == {B}
    assert [a["configuration"]["slack"]["transmissionTarget"]["opsOncallTarget"]["channelId"] for a in d["devops"].associations if a["serviceId"] == "svc-slack"] == [B]


def test_when_aws_keeps_one_link_the_first_channel_gets_it_back(d, started):  # noqa: F811
    d["devops"].one_slack_link = True
    assert call("PUT", OWNER, {"channels": [SA, SB]})[1]["agentSlack"] == "one-only"
    applied = linked(started)
    assert applied["slackOne"] is True and set(applied["slackLinks"]) == {A}
    left = [a for a in d["devops"].associations if a["serviceId"] == "svc-slack"]
    assert [a["associationId"] for a in left] == [applied["slackLinks"][A]["associationId"]]
    assert left[0]["configuration"]["slack"]["transmissionTarget"]["opsOncallTarget"]["channelId"] == A
    assert by_id()[SA]["agentPosts"] == "valid" and by_id()[SB]["agentPosts"] == "one-only"
    calls = d["devops"].names().count("associate_service")
    assert call("PUT", f"/api/agents/{started['id']}", {"repos": [GAME]})[0] in (200, 202)  # a deploy works and does not try again
    assert d["store"].get("AGENT", started["id"])["status"] == "ready" and d["devops"].names().count("associate_service") == calls


def test_linking_the_agent_again_leaves_who_hears_it_alone(d, started, monkeypatch):  # noqa: F811
    connect(A)
    connect(B)
    call("PUT", OWNER, {"channels": [SA]})
    assert call("PUT", OWNER, {"channels": [SA, SB], "mentions": {SB: WHO}})[0] == 200  # a colleague, meanwhile
    asked = []
    monkeypatch.setattr(app, "relink_agent", lambda name: asked.append(name) or "linked")
    status, body, _ = call("PUT", OWNER, {"link": True})
    assert status == 200 and body["agentSlack"] == "linked" and asked == [GAME]
    assert [c["id"] for c in body["channels"]] == [SA, SB] and body["mentions"] == {SB: WHO}
    assert call("PUT", OWNER, {"mentions": {}})[1]["agentSlack"] == "none" and asked == [GAME]
    assert call("PUT", OWNER, {"link": "yes"})[0] == 400


def test_a_link_from_before_the_lists_is_kept(d, started):  # noqa: F811
    call("PUT", OWNER, {"channels": [SA]})
    applied = linked(started)
    link = applied.pop("slackLinks")[A]
    d["store"].set_fields("AGENT", started["id"], {"applied": {**applied, "slack": {"channel": A, **link}}})
    assert by_id()[SA]["agentPosts"] == "valid"
    call("PUT", OWNER, {"channels": [SA, SB]})
    applied = linked(started)
    assert applied["slackLinks"][A]["associationId"] == link["associationId"] and set(applied["slackLinks"]) == {A, B} and "slack" not in applied


def test_the_agent_waits_for_somebody_to_authorize_it(d, started):  # noqa: F811
    d["devops"].slack_status = "pending-confirmation"
    assert call("PUT", OWNER, {"channels": [SA]})[1]["agentSlack"] == "waiting"
    assert by_id()[SA]["agentPosts"] == "pending-confirmation"
    d["devops"].slack_status = "valid"
    assert by_id()[SA]["agentPosts"] == "valid"


def test_a_test_message_makes_a_link_that_does_not_work_again(d, started):  # noqa: F811
    d["devops"].slack_status = "invalid"
    call("PUT", OWNER, {"channels": [SA]})
    old = linked(started)["slackLinks"][A]["associationId"]
    d["devops"].slack_status = "valid"
    call("POST", f"/api/channels/{SA}/test")
    link = linked(started)["slackLinks"][A]
    assert link["status"] == "valid" and link["associationId"] != old


# --- the workspace and channel in what people paste ----------------------------------------------------

ADDRESSES = [
    (f"https://app.slack.com/client/T0DEVTEAM1/{A}", A, "T0DEVTEAM1"),
    (f"https://app.slack.com/client/T0DEVTEAM1/{A}/thread/{A}-1700000000.000100", A, "T0DEVTEAM1"),
    (f"https://app.slack.com/client/E0BIGCORP1/{A}", A, ""),
    (f"https://acme.slack.com/archives/{A}", A, ""),
    (f"https://acme.slack.com/archives/{A}/p1700000000000100?thread_ts=1700000000.000100", A, ""),
    (f"https://acme.enterprise.slack.com/archives/{A}", A, ""),
    (f"  {A.lower()} ", A, ""), ("G0123ABCD1", "G0123ABCD1", ""),
    ("D0123ABCD1", "direct", ""), ("https://app.slack.com/client/T0DEVTEAM1/D0123ABCD1", "direct", ""),
    ("#general", "", ""), ("", "", ""), (f"https://evil.example/archives/{A}", "", ""), ("https://acme.slack.com/", "", "")]


@pytest.mark.parametrize("text,channel,team", ADDRESSES)
def test_every_slack_address_people_copy(text, channel, team):
    if channel in ("", "direct"):
        with pytest.raises(slack.NotAnAddress, match="direct message" if channel else "not a Slack channel"):
            slack.parse_address(text)
    else:
        assert slack.parse_address(text) == {"channel": channel, "team": team}


def test_with_one_channel_again_the_limit_of_aws_is_forgotten(d, started):  # noqa: F811
    d["devops"].one_slack_link = True
    call("PUT", OWNER, {"channels": [SA, SB]})
    call("PUT", OWNER, {"channels": [SB]})
    assert set(linked(started)["slackLinks"]) == {B} and "slackOne" not in linked(started)
    d["devops"].one_slack_link = False
    assert call("PUT", OWNER, {"channels": [SB, SA]})[1]["agentSlack"] == "linked"


# --- the same one twice, and a removal that is not finished ----------------------------------------------

def test_the_same_teams_link_again_is_the_same_channel(d):  # noqa: F811
    first = connect_teams("Ops")
    status, body, _ = call("POST", "/api/channels", {"kind": "teams", "address": TEAMS_LINK, "name": "On call"})
    assert status == 200 and body["channel"]["id"] == first and body["channel"]["name"] == "On call" and body["tested"]
    assert list(by_id()) == [first] and "linkHash" not in json.dumps(body)
    other = connect_teams("Two", TEAMS_LINK + "2")
    status, body, _ = call("PUT", f"/api/channels/{other}", {"address": TEAMS_LINK})
    assert status == 409 and "On call" in body["error"]
    assert call("PUT", f"/api/channels/{other}", {"address": TEAMS_LINK + "2"})[0] == 200


def test_a_teams_link_from_before_is_known_too(d):  # noqa: F811
    first = connect_teams("Ops")
    row = channels.known()[first]
    d["store"].set_fields("CHANNEL", first, {"linkHash": ""})
    assert row["linkHash"] and call("POST", "/api/channels", {"kind": "teams", "address": TEAMS_LINK})[1]["channel"]["id"] == first


@pytest.mark.parametrize("why", ["refused", "busy"])
def test_a_slack_channel_stays_until_no_agent_posts_there(d, started, monkeypatch, why):  # noqa: F811
    from devops_agent_lambdas.crew import channel_routes
    monkeypatch.setattr(channel_routes, "BUSY_WAIT", 0)
    connect(A, "#ops")
    assert call("PUT", OWNER, {"channels": [SA]})[0] == 200
    assert set(linked(started)["slackLinks"]) == {A}
    if why == "refused":
        d["devops"].fail_on = "disassociate_service"
    else:
        assert d["store"].claim("AGENT", started["id"], "applying", d["now_ms"](), 60_000)
    for _ in range(2):  # also when it is not chosen anywhere any more
        status, body, _ = call("DELETE", f"/api/channels/{SA}")
        assert status == (502 if why == "refused" else 409) and "#ops is not fully removed" in body["error"] and started["name"] in body["error"]
        assert "not fully removed" in by_id()[SA]["problem"] and by_id()[SA]["usedBy"] == []
    d["devops"].fail_on = None
    d["store"].release("AGENT", started["id"], "applying")
    assert call("DELETE", f"/api/channels/{SA}")[0] == 200 and not linked(started)["slackLinks"] and SA not in by_id()


def test_a_channel_that_is_connected_again_is_not_half_removed(d):  # noqa: F811
    connect(A, "#ops")
    d["store"].set_fields("CHANNEL", SA, {"removing": True})
    call("PUT", NOTIFY, {"channels": []})
    assert by_id()[SA]["problem"]
    connect(A)
    assert not by_id()[SA]["problem"]
