"""Crew room: the calls about Jira (crew/jira_routes.py), against scripts/fake_jira.py."""

import json

import pytest
from botocore.exceptions import ClientError

from crew_samples import GAME, SHOP
from devops_agent_lambdas import cases
from devops_agent_lambdas.crew import app
from test_crew import call, d, recruit  # noqa: F401 - d is a fixture
from test_crew_desk import ME, full, get, lines  # noqa: F401 - full is a fixture

SIGN_IN = {"site": "https://Example.atlassian.net/jira/projects?x=1", "clientId": "test-client", "clientSecret": "test-value"}
SECRET = "acme-pilot-crew-jira"


@pytest.fixture
def site(full):  # noqa: F811
    return full["jira"]().site


def connect():
    status, body, _ = call("PUT", "/api/jira", SIGN_IN)
    assert status == 200, body
    return body


def choose(repo=SHOP, project="SHOP", kind="10001"):
    return call("PUT", f"/api/repos/{repo}/jira", {"projectKey": project, "typeId": kind})[:2]


def step():
    return next(s for s in get("/api/setup")["steps"] if s["id"] == "jira")


def test_before_the_sign_in(site):
    body = get("/api/jira")
    assert (body["connected"], body["site"], body["problem"]) == (False, "", "")
    assert "read:jira-work" in body["adminText"] and "password manager" in body["adminText"]
    assert {r["projectKey"] for r in body["routes"]} == {""}
    for method, path, data in (("GET", "/api/jira/projects", None), ("PUT", f"/api/repos/{SHOP}/jira", {"projectKey": "SHOP", "typeId": "10001"})):
        assert call(method, path, data)[:2] == (409, {"error": "Sign in to Jira first."})
    assert step()["state"] == "todo" and step()["optional"]


def test_the_sign_in_is_tried_and_then_stored_out_of_sight(full, site):  # noqa: F811
    body = connect()
    assert body["connected"] and body["site"] == "example.atlassian.net"
    stored = json.loads(full["secrets"].secrets[SECRET]["value"])
    assert stored == site.secret and full["secrets"].secrets[SECRET]["tags"]
    assert cases.setting("jira")["by"] == ME
    seen = json.dumps([body, get("/api/history"), get("/api/setup"), get("/api/board"), step()])
    assert "test-value" not in seen and "test-client" not in seen and site.secret["cloudId"] not in seen
    assert "the Jira sign-in" in lines()


@pytest.mark.parametrize("change, status, says", [
    ({"site": "example.com"}, 400, "looks like yourcompany.atlassian.net"), ({"site": "a.atlassian.net.example.com"}, 400, "looks like"),
    ({"site": ""}, 400, "looks like"), ({"clientSecret": ""}, 400, "Fill in"), ({"clientSecret": "wrong"}, 502, "Jira refused the sign-in."),
    ({"site": "other.atlassian.net"}, 502, "no access to other.atlassian.net")])
def test_nothing_is_stored_when_the_sign_in_fails(full, site, change, status, says):  # noqa: F811
    got = call("PUT", "/api/jira", {**SIGN_IN, **change})
    assert got[0] == status and says in got[1]["error"] and "wrong" not in got[1]["error"]
    assert SECRET not in full["secrets"].secrets and not cases.setting("jira").get("site")


def test_choosing_a_project_and_a_type(site):
    connect()
    assert get("/api/jira/projects", q="web") == {"projects": [{"key": "SHOP", "name": "Web shop"}], "more": False}
    assert "HELP" not in [p["key"] for p in get("/api/jira/projects")["projects"]]
    found = {t["name"]: (t["usable"], t["why"]) for t in get("/api/jira/types", project="SHOP")["types"]}
    assert found == {"Task": (True, ""), "Bug": (False, "It needs a field we do not fill in: Team.")}
    choice = {"projectKey": "SHOP", "projectName": "Web shop", "typeId": "10001", "typeName": "Task"}
    assert choose() == (200, {"jira": choice})
    assert next(r for r in get("/api/jira")["routes"] if r["repo"] == SHOP) == {"repo": SHOP, **choice}
    assert choose(project="", kind="") == (200, {"jira": {}})
    assert lines().count(f"Jira tickets of {SHOP}") == 2


@pytest.mark.parametrize("project, kind, says", [("HELP", "10001", "customer service"), ("NOPE", "10001", "cannot use"), ("SHOP", "10002", "Team"),
                                                 ("SHOP", "10003", "from the list"), ("SHOP", "", "from the list")])
def test_the_server_checks_the_choice_again(site, project, kind, says):
    connect()
    status, body = choose(project=project, kind=kind)
    assert status == 400 and says in body["error"]


def test_an_unknown_crew_room_project_is_refused(site):
    connect()
    assert choose(repo="not-here")[0] == 404
    assert call("POST", "/api/jira/check", {"repo": "not-here"})[0] == 404
    assert call("POST", "/api/jira/check", {"repo": GAME})[0] == 409


def test_the_check_makes_nothing_and_the_test_makes_one(site):
    connect()
    choose()
    status, body, _ = call("POST", "/api/jira/check", {"repo": SHOP})
    assert status == 200 and [(s["step"], s["ok"]) for s in body["steps"]] == [("sign-in", True), ("project", True), ("type", True), ("may-create", True)]
    assert not site.issues
    assert call("POST", "/api/jira/test", {"repo": SHOP})[:2] == (200, {"key": "SHOP-1", "url": "https://example.atlassian.net/browse/SHOP-1"})
    assert site.issues["SHOP-1"]["fields"]["summary"] == "Test from the crew room"
    assert call("POST", "/api/jira/test", {"repo": SHOP})[0] == 409 and site.made() == 1


def test_a_refused_test_ticket_can_be_tried_again_at_once_but_not_an_unsure_one(site):
    connect()
    choose()
    site.fail("400-field")
    assert call("POST", "/api/jira/test", {"repo": SHOP})[0] == 502
    site.fail("timeout-after-saving")
    status, body, _ = call("POST", "/api/jira/test", {"repo": SHOP})
    assert status == 502 and "Look in Jira before you try again" in body["error"]
    assert call("POST", "/api/jira/test", {"repo": SHOP})[0] == 409 and site.made() == 1


def test_no_test_ticket_while_paused(site):
    connect()
    choose()
    call("PUT", "/api/pause", {"on": True})
    assert call("POST", "/api/jira/test", {"repo": SHOP})[0] == 409 and not site.issues


def test_the_check_says_what_is_missing(site):
    connect()
    choose()
    site.may.update(CREATE_ISSUES=False, ADD_COMMENTS=False)
    last = call("POST", "/api/jira/check", {"repo": SHOP})[1]["steps"][-1]
    assert not last["ok"] and "make tickets or add comments" in last["plain"]
    del site.types["10001"]
    last = call("POST", "/api/jira/check", {"repo": SHOP})[1]["steps"][-1]
    assert (last["step"], last["ok"]) == ("type", False) and "not there any more" in last["plain"]


def test_a_green_check_ends_the_trouble_and_a_failed_one_does_not(site):
    connect()
    choose()
    cases.db().transact([{"update": ("SETTING", "jira"), "set": {"problem": "Jira refused the sign-in.", "problemAt": 1}}])
    site.may["CREATE_ISSUES"] = False
    call("POST", "/api/jira/check", {"repo": SHOP})
    assert get("/api/jira")["problem"] == "Jira refused the sign-in."
    site.may["CREATE_ISSUES"] = True
    call("POST", "/api/jira/check", {"repo": SHOP})
    assert get("/api/jira")["problem"] == "" and step()["state"] == "done"


def test_a_sign_in_that_may_only_read_is_not_stored(full, site):  # noqa: F811
    site.scope = "read:jira-work"
    status, body, _ = call("PUT", "/api/jira", SIGN_IN)
    assert status == 502 and "tick write:jira-work too" in body["error"]
    assert SECRET not in full["secrets"].secrets and not cases.setting("jira").get("site")


def test_disconnect_removes_the_sign_in_and_the_choices(full, site):  # noqa: F811
    connect()
    choose()
    assert call("DELETE", "/api/jira")[:2] == (200, {"ok": True})
    assert SECRET not in full["secrets"].secrets
    assert not get("/api/jira")["connected"] and {r["projectKey"] for r in get("/api/jira")["routes"]} == {""}


def test_disconnect_stops_jira_also_when_the_sign_in_cannot_be_deleted(full, site, monkeypatch):  # noqa: F811
    connect()

    def refuse(**_):
        raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": ""}}, "DeleteSecret")
    monkeypatch.setattr(full["secrets"], "delete_secret", refuse)
    assert call("DELETE", "/api/jira")[0] == 502 and not get("/api/jira")["connected"]


def test_another_site_clears_the_choices_and_the_same_one_keeps_them(site):
    connect()
    choose()
    connect()
    assert next(r for r in get("/api/jira")["routes"] if r["repo"] == SHOP)["projectKey"] == "SHOP"
    site.site = "second.atlassian.net"
    assert call("PUT", "/api/jira", {**SIGN_IN, "site": "second.atlassian.net"})[0] == 200
    assert {r["projectKey"] for r in get("/api/jira")["routes"]} == {""}


def test_the_setup_step_follows(site):
    connect()
    assert step()["state"] == "todo"
    choose()
    assert (step()["state"], step()["proof"]) == ("done", "Tickets go to Web shop")
    cases.db().transact([{"update": ("SETTING", "jira"), "set": {"problem": "Jira refused the sign-in."}}])
    assert step()["state"] == "problem" and get("/api/jira")["problem"]


def test_a_case_shows_its_ticket_and_no_bookkeeping(site):
    cid = cases.page()[0][0]["sk"]
    cases.update(cid, {"jira": {"key": "SHOP-1", "url": "https://example.atlassian.net/browse/SHOP-1"}, "jiraUnsure": {"at": 1}, "jiraFrom": "x"})
    body = get(f"/api/cases/{cid}")
    assert body["jira"]["key"] == "SHOP-1" and ["Jira SHOP-1", "https://example.atlassian.net/browse/SHOP-1"] in body["links"]
    assert not {"jiraUnsure", "jiraFrom", "jiraAgain", "jiraAt"} & set(body)


def test_the_cloud_id_is_asked_only_when_atlassian_does_not_say_it(full, site):  # noqa: F811
    site.listed = False
    status, body, _ = call("PUT", "/api/jira", SIGN_IN)
    assert status == 409 and body["code"] == "need-cloud-id" and SECRET not in full["secrets"].secrets
    status, body, _ = call("PUT", "/api/jira", {**SIGN_IN, "cloudId": "not-this-one"})
    assert status == 409 and "not the Cloud ID" in body["error"] and SECRET not in full["secrets"].secrets
    status, body, _ = call("PUT", "/api/jira", {**SIGN_IN, "cloudId": site.secret["cloudId"]})
    assert status == 200 and body["connected"] and json.loads(full["secrets"].secrets[SECRET]["value"]) == site.secret
    assert site.secret["cloudId"] not in json.dumps(body) and "Cloud ID" in body["adminText"]
