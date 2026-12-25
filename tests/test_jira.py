"""Jira: one ticket per case, comments, limits, and every way it can go wrong (jira.py, and what desk.py,
cases.py and notify.py do for it). cases.py, desk.py and jira.py are real; the site is scripts/fake_jira.py.

Not proven here, because only a real Jira Cloud site can: that accessible-resources lists the site for a
service account's OAuth 2.0 sign-in; that the two classic scopes are enough for createmeta and mypermissions;
that createmeta names its lists issueTypes and fields; and how long a new ticket cannot be found by its label.
"""

import functools
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from botocore.exceptions import ClientError
from devops_agent_lambdas import cases, desk, jira, notify, outbound
from fake_jira import FakeJira
from memory_db import db  # noqa: F401
from test_desk import AGENT, ARN, SYMPTOM, decision, fire, ticket, world  # noqa: F401 - world is a fixture

DAY = cases.DAY


class Secrets:
    value = ""

    def get_secret_value(self, SecretId):  # noqa: N803
        assert SecretId == "acme-pilot-crew-jira"
        if not self.value:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": ""}}, "GetSecretValue")
        return {"SecretString": self.value}


@pytest.fixture
def site(world, monkeypatch):  # noqa: F811
    fake = FakeJira(clock=lambda: world.now)
    secrets = Secrets()
    secrets.value = json.dumps(fake.secret)
    monkeypatch.setattr(jira, "Client", functools.partial(jira.Client, request=fake.request))
    monkeypatch.setattr(jira, "_SECRETS", [secrets])
    monkeypatch.setattr(jira, "_CLIENT", {})
    monkeypatch.setenv("CREW_URL", "https://crew.example.com")
    world.db.items[("SETTING", "jira")] = {"pk": "SETTING", "sk": "jira", "site": fake.site, "connectedAt": 1, "problem": "", "problemAt": 0}
    project(world, "orders")
    fake.stored = secrets
    return fake


def project(world, name, **more):  # noqa: F811
    world.db.items[("REPO", name)] = {"pk": "REPO", "sk": name, "name": name, "jira": {
        "projectKey": "SHOP", "projectName": "Web shop", "typeId": "10001", "typeName": "Task"}, **more}


def asked(world, code="needs-human", arn=ARN, **more):  # noqa: F811
    """A case that was handed over just now."""
    cid = fire(world, arn)
    cases.move(cid, (cases.NEW,), cases.INVESTIGATING, {"repo": "orders"})
    cases.hand_over(cid, code, **{"found": "The disk is full.", "did": "We looked at the logs.", "todo": ["Make it bigger."], **more})
    return cid


def of(cid):
    return cases.get(cid)


def texts(cid):
    return [line["text"] for line in of(cid)["timeline"]]


def jobs(world):  # noqa: F811
    return [j for (pk, _), j in world.db.items.items() if pk == "JOB" and j.get("target") == "jira"]


# --- when, and what is in it ---------------------------------------------------------------------

def test_a_case_that_waits_ten_minutes_for_a_person_gets_a_ticket(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(9)
    assert not site.issues and "hand-over" in world.keys()  # the channel heard it at once
    world.minutes(3)
    assert list(site.issues) == ["SHOP-1"] and of(cid)["jira"] == {"key": "SHOP-1", "url": "https://example.atlassian.net/browse/SHOP-1"}
    made = site.issues["SHOP-1"]
    from fake_jira import text_of
    text = text_of(made["fields"]["description"])
    assert made["fields"]["summary"] == of(cid)["title"] and made["fields"]["labels"] == ["crew-room", cid]
    for part in ("The disk is full.", "We looked at the logs.", "Make it bigger.", "What you need to do", "Open in the crew room"):
        assert part in text
    assert made["comments"] == [] and of(cid)["jiraDelivery"] == "ok" and not of(cid).get("jiraUnsure")
    assert "The Jira ticket SHOP-1 was made." in texts(cid)
    assert ("Jira SHOP-1", "https://example.atlassian.net/browse/SHOP-1") in notify.links_of(of(cid))
    assert not jobs(world) and not [k for k in world.db.items if k[0] == "SETTING" and k[1].startswith("jira-")]  # no lease is left behind


def test_secrets_are_not_in_the_ticket(world, site):  # noqa: F811
    cid = asked(world, found="The password=hunter2hunter2 is wrong.")
    world.minutes(12)
    assert cid and "hunter2" not in json.dumps(site.issues)


def test_two_messages_at_the_same_time_make_one_ticket_and_one_comment(world, site):  # noqa: F811
    cid = asked(world)
    cases.say(cid, notify.note("update-1", notify.UPDATE, "There is more.", todo=["Read this."]))
    world.minutes(13)
    assert site.made() == 1
    [comment] = site.comments("SHOP-1")
    assert "There is more." in comment and f"Ref: {cid}/1/update-1/" in comment
    cases.say(cid, notify.note("update-2", notify.UPDATE, "Only news."))  # with a ticket it hears everything, at once
    world.minutes(1)
    assert len(site.comments("SHOP-1")) == 2


@pytest.mark.parametrize("code", ["daily-limit", "no-agent"])
def test_what_ends_within_ten_minutes_makes_no_ticket(world, site, code):  # noqa: F811
    cid = asked(world, code, found="", did="")
    world.minutes(5)
    assert cases.alarm_ok(ARN) and of(cid)["state"] == cases.SETTLED
    lines = texts(cid)
    world.minutes(10)
    assert not site.issues and not jobs(world)
    assert not [t for t in texts(cid)[len(lines):] if "Jira" in t] and of(cid)["jiraDelivery"] == ""


def test_a_new_hand_over_waits_its_own_ten_minutes(world, site):  # noqa: F811
    cid = asked(world, "daily-limit", found="", did="")
    world.minutes(5)
    cases.alarm_ok(ARN)
    world.minutes(40)
    cases.restart(cid, "Ann")
    cases.move(cid, (cases.NEW,), cases.INVESTIGATING, {"repo": "orders"})
    cases.hand_over(cid, "needs-human", found="x")
    world.minutes(9)
    assert not site.issues
    world.minutes(3)
    assert site.made() == 1


def test_a_pause_holds_the_ticket_and_a_settled_case_gets_none(world, site):  # noqa: F811
    cid = asked(world, "no-agent", found="", did="")
    cases.set_pause(True, "Ann")
    world.minutes(30)
    assert not site.issues and jobs(world)
    cases.alarm_ok(ARN)
    cases.set_pause(False, "Ann")
    world.minutes(20)
    assert not site.issues and not jobs(world) and of(cid)["jiraDelivery"] == ""


def test_no_ticket_without_a_choice_a_sign_in_or_for_a_test(world, site):  # noqa: F811
    cid = asked(world)
    note = notify.note("x", notify.NEEDS_YOU, "x")
    assert notify.JIRA in notify.targets(of(cid), note)
    assert notify.JIRA not in notify.targets({**of(cid), "test": True}, note)
    assert notify.JIRA not in notify.targets(of(cid), notify.note("x", notify.FIXED, "x"))
    world.db.items[("SETTING", "jira")]["site"] = ""  # disconnected while a message waits: it is dropped
    assert notify.JIRA not in notify.targets(of(cid), note)
    world.minutes(12)
    assert not site.issues and not jobs(world)
    world.db.items[("SETTING", "jira")]["site"] = site.site
    project(world, "orders", jira={})
    assert notify.JIRA not in notify.targets(of(cid), note)


def test_joined_cases_use_the_ticket_of_the_case_they_follow(world, site):  # noqa: F811
    parent = asked(world)
    child = asked(world, arn=f"{ARN}-2")
    world.minutes(5)
    cases.join(child, parent)
    world.minutes(15)
    assert site.made() == 1 and of(parent)["jira"]["key"] == "SHOP-1" and not of(child).get("jira")
    assert not jobs(world)
    late = asked(world, arn=f"{ARN}-3")
    assert cases.join(late, parent)
    world.minutes(12)
    assert site.made() == 1 and any("is about the same thing as" in c for c in site.comments("SHOP-1"))


@pytest.mark.parametrize("parent_is", ["open", "handed over"])
def test_a_joined_case_with_its_own_ticket_hears_the_outcome_there(world, site, parent_is):  # noqa: F811
    child, parent = asked(world), asked(world, arn=f"{ARN}-2")
    world.minutes(12)
    assert (of(child)["jira"]["key"], of(parent)["jira"]["key"]) == ("SHOP-1", "SHOP-2")
    cases.restart(child, "Ann")
    if parent_is == "open":
        cases.restart(parent, "Ann")
        cases.move(parent, (cases.NEW,), cases.INVESTIGATING)
    assert cases.join(child, parent)
    world.minutes(2)
    if parent_is == "open":
        [joined] = [c for c in site.comments("SHOP-1") if "handle them together" in c]
    else:
        [joined] = [c for c in site.comments("SHOP-1") if "is about the same thing as" in c]
    cases.move(parent, (cases.INVESTIGATING, cases.HANDED_OVER), cases.FIXED, reason="fixed",
               note=notify.note("fixed", notify.FIXED, cases.REASONS["fixed"]))
    world.minutes(3)
    for key in ("SHOP-1", "SHOP-2"):
        assert len([c for c in site.comments(key) if cases.REASONS["fixed"] in c]) == 1, key
    assert site.made() == 2 and not jobs(world)


def test_two_joined_cases_with_one_ticket_do_not_say_it_twice(world, site):  # noqa: F811
    old = asked(world)
    world.minutes(12)
    cases.update(old, {}, line="x")
    world.tick(2 * 3600)
    new = asked(world)  # a new case of the same alarm goes on in SHOP-1
    cases.restart(old, "Ann")  # and the newer one is joined to the older one
    cases.move(old, (cases.NEW,), cases.INVESTIGATING)
    assert of(new)["state"] == cases.JOINED
    world.minutes(2)
    cases.hand_over(old, "needs-human", found="The disk is full again.")
    world.minutes(12)
    assert site.made() == 1 and len([c for c in site.comments("SHOP-1") if "full again" in c]) == 1


def test_a_case_that_goes_on_in_the_same_ticket_says_it_once(world, site):  # noqa: F811
    """The older case has the ticket, and the newer one of the same alarm takes it over ten minutes after it waits."""
    old = asked(world)
    world.minutes(12)
    cases.move(old, (cases.HANDED_OVER,), cases.MERGED, {"mergedAt": world.now})
    world.tick()
    fire(world)
    assert of(old)["reason"] == "fix-did-not-help"
    world.tick()
    new = fire(world)
    assert of(old)["joinedTo"] == new
    cases.move(new, (cases.NEW,), cases.INVESTIGATING, {"repo": "orders"})
    cases.hand_over(new, "needs-human", found="It is the backup.")
    world.minutes(15)
    assert of(new)["jira"]["key"] == "SHOP-1" and len([c for c in site.comments("SHOP-1") if "It is the backup." in c]) == 1


def test_a_ticket_from_servicenow_can_have_a_jira_ticket_too(world, site, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SERVICENOW_MODE", "notes")
    cid = ticket(world)
    cases.move(cid, (cases.NEW,), cases.INVESTIGATING, {"repo": "orders"})
    cases.hand_over(cid, "needs-human", found="x")
    world.minutes(12)
    assert world.notes and site.made() == 1
    assert (of(cid)["ticketDelivery"], of(cid)["jiraDelivery"]) == ("ok", "ok")


# --- an alarm that keeps coming back ---------------------------------------------------------------

def again(world):  # noqa: F811
    """The alarm goes off again after its window, as a new case."""
    return asked(world)


def test_a_flapping_alarm_comments_on_its_open_ticket(world, site):  # noqa: F811
    first = asked(world)
    world.minutes(12)
    cases.done(first, "Ann")
    world.tick(2 * DAY)
    second = again(world)
    assert second != first
    world.minutes(12)
    assert site.made() == 1 and of(second)["jira"]["key"] == "SHOP-1"
    [comment] = site.comments("SHOP-1")
    assert comment.startswith("The alarm went off again.") and "The disk is full." in comment


@pytest.mark.parametrize("what", ["closed", "deleted", "old", "other project"])
def test_a_ticket_that_is_no_use_any_more_leads_to_a_new_one(world, site, what):  # noqa: F811
    first = asked(world)
    world.minutes(12)
    cases.done(first, "Ann")
    if what == "closed":
        site.issues["SHOP-1"]["status"] = "Done"
    elif what == "deleted":
        site.issues["SHOP-0"] = site.issues.pop("SHOP-1")
        site.issues["SHOP-0"]["fields"]["labels"] = []
        site.issues["SHOP-1x"] = {"fields": {"labels": []}, "id": "0", "at": 0}  # the next one has another number
    elif what == "other project":
        world.db.items[("REPO", "orders")]["jira"]["projectKey"] = "OPS"
    world.tick((8 if what == "old" else 2) * DAY)
    second = again(world)
    world.minutes(12)
    assert of(second)["jira"]["key"] not in ("", "SHOP-1")
    assert cases.route_of(ARN)["jira"]["key"] == of(second)["jira"]["key"]


def test_the_21st_ticket_of_a_day_is_not_made_and_the_team_hears_it_once(world, site):  # noqa: F811
    ids = [asked(world, arn=f"{ARN}-{n}") for n in range(23)]
    world.minutes(20)
    without = [cid for cid in ids if not of(cid).get("jira")]
    assert site.made() == 20 and len(without) == 3
    assert all("No Jira ticket: 20 were made today." in texts(cid) and of(cid)["jiraDelivery"] == "" for cid in without)
    assert world.keys().count("jira-limit") == 1
    world.tick(DAY)
    late = asked(world, arn=f"{ARN}-late")
    world.minutes(12)
    assert of(late)["jira"]["key"] == "SHOP-21"


# --- it is never a person ---------------------------------------------------------------------------

def test_a_jira_ticket_never_counts_as_a_person_who_was_reached(world, site):  # noqa: F811
    cid = asked(world)
    world.send_fails["slack-default"] = notify.NotDelivered("Slack says no.")
    world.minutes(80)
    assert site.made() == 1 and of(cid)["jiraDelivery"] == "ok"
    assert of(cid)["delivery"] == "failed" and not of(cid).get("reached")


def test_a_jira_message_that_still_waits_does_not_hide_that_nobody_was_reached(world, site):  # noqa: F811
    cid = asked(world)
    [job] = [j for (pk, _), j in world.db.items.items() if pk == "JOB" and j["target"] == "slack-default"]
    cases.gave_up({**job}, "Slack says no.")
    assert jobs(world) and of(cid)["delivery"] == "failed"


def test_trouble_with_jira_holds_nothing_else_up(world, site):  # noqa: F811
    cid = asked(world)
    site.fail(*["500"] * 50)
    world.minutes(100)
    assert world.keys().count("hand-over") == 1 and of(cid)["delivery"] == "ok"
    assert of(cid)["jiraDelivery"] == "failed" and any(t.startswith("Could not send to Jira: ") for t in texts(cid))


# --- no clear answer ----------------------------------------------------------------------------------

@pytest.mark.parametrize("fault", ["timeout-after-saving", "500-after-saving"])
def test_a_ticket_that_was_made_without_an_answer_is_found_by_its_label(world, site, fault):  # noqa: F811
    cid = asked(world)
    world.minutes(10)
    site.fail(fault)
    world.minutes(1)
    assert site.made() == 1 and not of(cid).get("jira") and of(cid)["jiraUnsure"]["tries"] == 1
    world.minutes(4)
    assert site.made() == 1 and of(cid)["jira"]["key"] == "SHOP-1" and site.comments("SHOP-1") == []
    assert of(cid)["jiraDelivery"] == "ok" and not of(cid)["jiraUnsure"]


def test_at_most_two_tickets_are_tried_then_a_person_hears_it(world, site):  # noqa: F811
    cid = asked(world)
    site.search_lag = DAY  # the search never finds them in time
    world.minutes(10)
    site.fail("timeout-after-saving", "ok", "timeout-after-saving")
    failed = world.minutes(10)
    assert site.made() == 2 and failed == 1 and of(cid)["jiraDelivery"] == "failed"
    assert any(jira.UNSURE in t for t in texts(cid))
    cases.say(cid, notify.note("update-1", notify.UPDATE, "More.", todo=["x"]))
    world.minutes(5)
    assert site.made() == 2
    world.tick(DAY)  # now the search knows them: the older one is used
    cases.say(cid, notify.note("update-2", notify.UPDATE, "Even more.", todo=["x"]))
    world.minutes(3)
    assert site.made() == 2 and of(cid)["jira"]["key"] == "SHOP-1"


def test_a_call_that_never_left_is_simply_made_again(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(10)
    site.fail("never-sent")
    world.minutes(1)
    assert not of(cid)["jiraUnsure"]
    world.minutes(3)
    assert site.made() == 1 and ("GET", "/search/jql") not in site.calls


def test_a_crash_after_the_ticket_was_made_makes_no_second_one(world, site):  # noqa: F811
    from memory_db import Crash
    cid = asked(world)
    world.minutes(10)
    create, calls = FakeJira._create, []

    def dies(self, fields):
        calls.append(create(self, fields))
        raise Crash
    site._create = functools.partial(dies, site)
    with pytest.raises(Crash):
        world.minutes(1)
    del site._create
    world.minutes(10)
    assert site.made() == 1 and of(cid)["jira"]["key"] == "SHOP-1" and of(cid)["jiraDelivery"] == "ok"


def test_a_comment_without_an_answer_is_not_written_twice(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(12)
    cases.say(cid, notify.note("update-1", notify.UPDATE, "Only news."))
    answer, lost = site._api, []

    def loses_the_first_comment(method, path, params, body, fault):
        first = method == "POST" and not lost
        lost.extend([path] if first else [])
        return answer(method, path, params, body, "timeout-after-saving" if first else fault)
    site._api = loses_the_first_comment
    world.minutes(4)
    assert lost == ["/issue/SHOP-1/comment"] and len(site.comments("SHOP-1")) == 1 and not jobs(world)


def test_another_run_that_is_at_it_is_waited_for(world, site):  # noqa: F811
    cid = asked(world)
    token = cases.lease(f"jira-{cid}", 10_000)
    world.minutes(15)
    assert token and not site.issues and jobs(world)[0]["attempts"] == 0  # not a failed try


# --- refusals --------------------------------------------------------------------------------------------

def test_a_refused_sign_in_is_shown_and_tried_again(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(10)
    site.fail("401", "401")
    world.minutes(1)
    assert cases.setting("jira")["problem"] == "Jira refused the sign-in." and cases.setting("jira")["problemAt"]
    site.faults.clear()
    world.minutes(3)
    assert of(cid)["jira"] and cases.setting("jira")["problem"] == ""


def test_a_missing_right_is_said_on_the_case_and_not_called_a_refused_sign_in(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(10)
    site.fail(*["403"] * 50)
    world.minutes(100)
    assert cases.setting("jira")["problem"] == "" and of(cid)["jiraDelivery"] == "failed"
    assert any("check what the service account may do" in t for t in texts(cid))


def test_a_token_that_ended_early_is_replaced(world, site):  # noqa: F811
    client = jira.connect()
    client.projects()
    site.tokens.clear()
    assert client.projects()[0]


def test_a_ticket_that_is_gone_is_not_made_again(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(12)
    site.issues.clear()
    cases.say(cid, notify.note("update-1", notify.UPDATE, "More.", todo=["x"]))
    world.minutes(2)
    assert any("The Jira ticket is gone." in t for t in texts(cid)) and of(cid)["jiraDelivery"] == "failed"
    cases.say(cid, notify.note("update-2", notify.UPDATE, "More.", todo=["x"]))
    world.minutes(30)
    assert not site.issues and not jobs(world)


def test_a_refused_field_is_named_and_not_tried_again(world, site):  # noqa: F811
    world.db.items[("REPO", "orders")]["jira"]["typeId"] = "10002"  # it asks for the field Team since
    cid = asked(world)
    failed = world.minutes(12)
    assert failed == 1 and any("because of this field: Team." in t for t in texts(cid)) and not jobs(world)
    assert not of(cid)["jiraUnsure"]
    assert [i["n"] for (pk, sk), i in world.db.items.items() if pk == "COUNT" and "#jira#" in sk] == [0]  # the count is given back


def test_too_many_calls_wait_as_long_as_jira_says(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(10)
    site.fail("429")
    world.minutes(1)
    [job] = jobs(world)
    assert job["dueAt"] >= world.now - 60 + 120
    world.minutes(3)
    assert of(cid)["jira"]


def test_the_ticket_of_another_site_is_left_alone(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(12)
    world.db.items[("CASE", cid)]["jira"]["url"] = "https://before.atlassian.net/browse/SHOP-1"
    cases.say(cid, notify.note("update-1", notify.UPDATE, "More."))
    world.minutes(2)
    assert site.comments("SHOP-1") == [] and not jobs(world)


def test_a_person_who_is_asked_after_a_change_of_site_gets_a_ticket_there(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(12)
    old = "https://before.atlassian.net/browse/SHOP-1"
    world.db.items[("CASE", cid)]["jira"]["url"] = old
    site.issues.clear()  # the new site is empty, so its first ticket is a SHOP-1 too
    cases.restart(cid, "Ann")
    cases.move(cid, (cases.NEW,), cases.INVESTIGATING, {"repo": "orders"})
    cases.hand_over(cid, "needs-human", found="Still full.")
    world.minutes(9)
    assert not site.issues
    world.minutes(1)
    site.fail("timeout-after-saving")  # it is found by its label, although the old one had the same key
    world.minutes(6)
    assert site.made() == 1 and of(cid)["jira"] == {"key": "SHOP-1", "url": "https://example.atlassian.net/browse/SHOP-1"}
    assert old in json.dumps(site.issues["SHOP-1"]["fields"]["description"]) and not jobs(world)
    assert "The Jira ticket SHOP-1 is on the site we used before, so a new one is needed." in texts(cid)


# --- another project --------------------------------------------------------------------------------------

def moved(world, cid, how, repo="billing"):  # noqa: F811
    """The case is investigated again, now for another project, and a person is asked again."""
    if how == "a person chose it":
        cases.decide(ARN, "Ann", repo=repo)
    world.decision = decision(repo=repo, how="alarm tag", agent=AGENT)
    assert cases.restart(cid, "Ann") == "restarted"
    world.minutes(1)
    assert of(cid)["state"] == cases.INVESTIGATING and of(cid)["repo"] == repo
    cases.hand_over(cid, "needs-human", found="Billing finding.")
    world.minutes(12)


@pytest.mark.parametrize("how", ["a person chose it", "its tag was changed"])
def test_a_case_that_moves_to_another_project_gets_a_ticket_there(world, site, how):  # noqa: F811
    project(world, "billing", jira={"projectKey": "OPS", "projectName": "Operations", "typeId": "10001", "typeName": "Task"})
    cid = asked(world)
    world.minutes(12)
    before = site.comments("SHOP-1")
    moved(world, cid, how)
    assert of(cid)["jira"]["key"] == "OPS-1" and [t["key"] for t in of(cid)["jiraBefore"]] == ["SHOP-1"]
    assert site.comments("SHOP-1") == before and "Billing finding." in json.dumps(site.issues["OPS-1"]["fields"])
    assert "The earlier Jira ticket SHOP-1" in json.dumps(site.issues["OPS-1"]["fields"])
    assert "The Jira ticket SHOP-1 belongs to another project, so it gets no more comments." in texts(cid) and not jobs(world)


def test_two_projects_with_the_same_jira_project_keep_the_ticket(world, site):  # noqa: F811
    project(world, "billing")
    cid = asked(world)
    world.minutes(12)
    moved(world, cid, "a person chose it")
    assert site.made() == 1 and of(cid)["jira"]["key"] == "SHOP-1" and any("Billing finding." in c for c in site.comments("SHOP-1"))


def test_a_ticket_that_is_gone_does_not_keep_the_next_project_from_its_own(world, site):  # noqa: F811
    project(world, "billing", jira={"projectKey": "OPS", "projectName": "Operations", "typeId": "10001", "typeName": "Task"})
    project(world, "invoices")  # it uses SHOP, like orders
    cid = asked(world)
    world.minutes(12)
    world.db.items[("CASE", cid)].update(jira={}, jiraGone=True)
    moved(world, cid, "a person chose it", "invoices")
    assert site.made() == 1 and not of(cid)["jira"]
    moved(world, cid, "a person chose it")
    assert of(cid)["jira"]["key"] == "OPS-1" and not of(cid)["jiraGone"]


@pytest.mark.parametrize("repo, key", [("orders", "SHOP-1"), ("billing", "OPS-1")])
def test_a_tag_that_could_not_be_read_for_once_does_not_cost_the_ticket(world, site, repo, key):  # noqa: F811
    project(world, "billing", jira={"projectKey": "OPS", "projectName": "Operations", "typeId": "10001", "typeName": "Task"})
    cid = asked(world, arn=SYMPTOM)  # the main agent takes this one when its project is not known
    world.minutes(12)
    world.decision = decision(repo="", code="lookup-failed")
    cases.restart(cid, "Ann")
    world.minutes(1)
    assert of(cid)["repo"] == "" and of(cid)["jira"]["key"] == "SHOP-1"
    cases.hand_over(cid, "needs-human", found="Nothing.")
    moved(world, cid, "its tag was changed", repo)
    assert of(cid)["jira"]["key"] == key
    assert any("belongs to another project" in t for t in texts(cid)) is (repo == "billing")


# --- the client --------------------------------------------------------------------------------------------

def test_no_sign_in_in_an_error(site):
    client = jira.Client({**site.secret, "clientSecret": "wrong-value"})
    with pytest.raises(jira.JiraError) as caught:
        client.projects()
    assert "wrong-value" not in repr(caught.value) and "test-client" not in repr(caught.value) and caught.value.status == 401


def test_the_site_is_found_by_its_address(site):
    client = jira.Client({k: v for k, v in site.secret.items() if k != "cloudId"})
    assert client.site_id() == site.secret["cloudId"]
    with pytest.raises(jira.JiraError, match="has no access to other.atlassian.net"):
        jira.Client({**site.secret, "site": "other.atlassian.net"}).site_id()


@pytest.mark.parametrize("address", ["", "example.com", "a.b.atlassian.net", "x.atlassian.net.evil.example", "x.atlassian.net/y"])
def test_only_an_atlassian_site_is_called(address):
    with pytest.raises(jira.JiraError):
        jira.Client({"site": address, "clientId": "a", "clientSecret": "b"})


def test_types_say_why_they_cannot_be_used(site):
    site.types["10004"] = {"name": "Idea", "more": {}, "without": ("labels",)}
    site.types["10005"] = {"name": "Many fields", "more": {f"customfield_{n}": (f"F{n}", n == 99) for n in range(100)}}
    found = {t["name"]: t["why"] for t in jira.connect().types("SHOP")}
    assert found == {"Task": "", "Bug": "It needs a field we do not fill in: Team.", "Idea": "It has no field called Labels, and we need it.",
                     "Many fields": "It needs a field we do not fill in: F99."}  # also on the second page


def test_projects_of_a_service_desk_are_never_offered(site, monkeypatch):
    assert [p["key"] for p in jira.connect().projects()[0]] == ["SHOP", "OPS"]
    monkeypatch.setattr(jira, "KINDS", ("software",))
    assert jira.connect().project("HELP") is None


def test_strange_answers_are_errors_in_words(site):
    for body in (b"<html>", b"[]", b'"x"', b"{}"):
        client = jira.Client(site.secret)
        real = client._request
        client._request = lambda *a, body=body, real=real, **k: real(*a, **k) if "auth." in a[1] else outbound.Reply(200, {}, body)
        for ask in (client.projects, lambda c=client: c.types("SHOP"), lambda c=client: c.labelled("x"), lambda c=client: c.open("SHOP-1"),
                    lambda c=client: c.create("SHOP", "10001", "x", ["x"], [])):
            with pytest.raises(jira.JiraError):
                ask()


def test_the_document_is_plain_text(site):
    doc = jira.document(["one\n\ntwo", ("ul", ["[link](https://x.example)"]), ("a", "Case", "https://crew.example.com/")])
    assert [n["type"] for n in doc["content"][0]["content"]] == ["text", "hardBreak", "hardBreak", "text"]
    assert "marks" not in json.dumps(doc["content"][1]) and "marks" in json.dumps(doc["content"][2])


def test_the_desk_sends_no_jira_job_to_servicenow(world, site):  # noqa: F811
    assert desk._jira() is jira and notify.TICKETS == {"servicenow", "jira"}


# --- a ticket somebody closed, and moments that meet ---------------------------------------------------------

def merged_and_back(world, cid):  # noqa: F811
    """The fix of this case was merged and did not help."""
    cases.move(cid, (cases.HANDED_OVER,), cases.PR_OPEN, {"links": {"pr": "https://github.com/acme-ab/orders/pull/7"}})
    cases.move(cid, (cases.PR_OPEN,), cases.MERGED, {"mergedAt": int(world.now)})
    cases.hand_over(cid, "fix-did-not-help", found="Still full.")


@pytest.mark.parametrize("why", ["the fix did not help", "investigated again"])
def test_a_person_is_asked_again_in_a_new_ticket_when_the_old_one_is_closed(world, site, why):  # noqa: F811
    cid = asked(world)
    world.minutes(12)
    site.issues["SHOP-1"]["status"] = "Done"
    if why == "investigated again":
        cases.restart(cid, "Ann")
        cases.move(cid, (cases.NEW,), cases.INVESTIGATING, {"repo": "orders"})
        cases.hand_over(cid, "needs-human", found="Still full.")
    else:
        merged_and_back(world, cid)
    world.minutes(8)
    assert site.made() == 1  # a new ticket always waits the ten minutes
    world.minutes(5)
    assert site.made() == 2 and of(cid)["jira"]["key"] == "SHOP-2" and [t["key"] for t in of(cid)["jiraBefore"]] == ["SHOP-1"]
    from fake_jira import text_of
    text = json.dumps(site.issues["SHOP-2"]["fields"]["description"])
    assert "browse/SHOP-1" in text and "Still full." in text_of(site.issues["SHOP-2"]["fields"]["description"])
    assert "The Jira ticket SHOP-1 is closed, so a new one is needed." in texts(cid) and not jobs(world)
    assert not [c for c in site.comments("SHOP-1") if "Still full." in c]
    assert cases.route_of(ARN)["jira"]["key"] == "SHOP-2"


def test_the_search_for_a_lost_new_ticket_does_not_find_the_closed_one(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(12)
    site.issues["SHOP-1"]["status"] = "Done"
    merged_and_back(world, cid)
    answer, lost = site._api, []

    def loses_the_new_ticket(method, path, params, body, fault):
        first = (method, path) == ("POST", "/issue") and not lost
        lost.extend([path] if first else [])
        return answer(method, path, params, body, "timeout-after-saving" if first else fault)
    site._api = loses_the_new_ticket
    world.minutes(20)
    assert lost and site.made() == 2 and of(cid)["jira"]["key"] == "SHOP-2"


@pytest.mark.parametrize("key", ["reminder", "fix-reminder"])
def test_news_and_reminders_never_lead_to_a_new_ticket(world, site, key):  # noqa: F811
    cid = asked(world)
    world.minutes(12)
    site.issues["SHOP-1"]["status"] = "Done"
    cases.say(cid, notify.note("update-1", notify.UPDATE, "Only news."))
    cases.say(cid, notify.note(key, notify.NEEDS_YOU, "Nobody has taken this yet."))
    world.minutes(20)
    assert site.made() == 1 and not jobs(world) and of(cid)["jira"]["key"] == "SHOP-1"


def test_the_ticket_hears_that_the_case_is_over_when_its_answer_was_lost(world, site):  # noqa: F811
    cid = asked(world, "daily-limit", found="", did="")
    world.minutes(10)
    site.fail("timeout-after-saving")
    world.minutes(1)
    assert site.made() == 1 and of(cid)["jiraUnsure"]
    assert cases.alarm_ok(ARN) and of(cid)["state"] == cases.SETTLED
    world.minutes(5)
    assert site.made() == 1 and of(cid)["jira"]["key"] == "SHOP-1"
    assert any("is back to normal" in c for c in site.comments("SHOP-1")) and not jobs(world)


def test_a_case_that_ends_while_its_ticket_is_made_says_so_there(world, site):  # noqa: F811
    cid = asked(world, "daily-limit", found="", did="")
    world.minutes(10)
    create = FakeJira._create

    def ends(self, fields):
        cases.alarm_ok(ARN)
        return create(self, fields)
    site._create = functools.partial(ends, site)
    world.minutes(5)
    assert of(cid)["state"] == cases.SETTLED and site.made() == 1 and of(cid)["jira"]["key"] == "SHOP-1"
    assert any("is back to normal" in c for c in site.comments("SHOP-1")) and not jobs(world)


def test_a_case_that_ends_just_before_its_ticket_is_made_gets_none(world, site, monkeypatch):  # noqa: F811
    cid = asked(world, "daily-limit", found="", did="")
    world.minutes(10)
    count = jira._count
    monkeypatch.setattr(jira, "_count", lambda case: (cases.alarm_ok(ARN), count(case))[1])
    world.minutes(10)
    assert of(cid)["state"] == cases.SETTLED and not site.issues and not jobs(world) and not of(cid).get("jiraUnsure")


def test_a_second_hand_over_within_the_first_ten_minutes_waits_its_own_ten(world, site):  # noqa: F811
    cid = asked(world, "daily-limit", found="", did="")
    world.minutes(5)
    cases.alarm_ok(ARN)
    cases.restart(cid, "Ann")
    cases.move(cid, (cases.NEW,), cases.INVESTIGATING, {"repo": "orders"})
    world.minutes(2)
    cases.hand_over(cid, "needs-human", found="x")
    world.minutes(8)  # more than ten since the first
    assert not site.issues
    world.minutes(4)
    assert site.made() == 1


def test_a_deleted_ticket_is_nobodys_error(world, site):  # noqa: F811
    cid = asked(world)
    world.minutes(12)
    site.issues.clear()
    cases.say(cid, notify.note("update-1", notify.UPDATE, "More."))
    assert world.minutes(3) == 0  # the desk's error alarm counts these
    assert "The Jira ticket is gone." in texts(cid)


# --- the Cloud ID ----------------------------------------------------------------------------------------------

def test_a_person_can_tell_the_cloud_id_when_atlassian_does_not(site):
    site.listed = False
    client = jira.Client({k: v for k, v in site.secret.items() if k != "cloudId"})
    with pytest.raises(jira.NeedsCloudId, match="does not tell us the Cloud ID"):
        client.site_id()
    for wrong in ("../x", "11111111-2222-3333-4444-000000000000"):
        with pytest.raises(jira.NeedsCloudId, match="This is not the Cloud ID"):
            client.site_id(wrong)
    assert client.site_id(site.secret["cloudId"]) == site.secret["cloudId"] and client.projects()[0]


def test_the_cloud_id_of_another_site_is_refused(site, monkeypatch):
    site.listed = False
    real = site._answer
    monkeypatch.setattr(site, "_answer", lambda m, p, *a: site._json(200, {"baseUrl": "https://other.atlassian.net"}) if p == "/serverInfo" else real(m, p, *a))
    with pytest.raises(jira.NeedsCloudId):
        jira.Client(site.secret).site_id(site.secret["cloudId"])


def test_a_wrong_sign_in_is_not_taken_for_a_missing_cloud_id(site):
    site.listed = False
    with pytest.raises(jira.JiraError, match="refused the sign-in") as caught:
        jira.Client({**site.secret, "clientSecret": "wrong"}).site_id()
    assert not isinstance(caught.value, jira.NeedsCloudId)


# --- what the sign-in may do -------------------------------------------------------------------------------------

@pytest.mark.parametrize("scope, fine", [
    ("read:jira-work", False), ("read:jira-work write:issue:jira", False), ("read:jira-work write:jira-work", True),
    ("read:jira-work write:issue:jira write:comment:jira", True), (None, True)])
def test_a_sign_in_that_may_only_read_is_no_sign_in(site, scope, fine):
    site.scope = scope
    choice = {"projectKey": "SHOP", "typeId": "10001"}
    steps = jira.check(jira.Client(site.secret), choice)
    assert [s["ok"] for s in steps] == [True, True, True, fine]
    if fine:
        assert jira.Client(site.secret).site_id()
        return
    assert steps[-1]["plain"] == "The sign-in may only read. Ask your Atlassian admin to tick write:jira-work too."
    with pytest.raises(jira.JiraError, match="may only read"):
        jira.Client(site.secret).site_id()
