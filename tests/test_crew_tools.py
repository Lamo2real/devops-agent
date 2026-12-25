"""Other tools (MCP servers) in the crew room: connecting, choosing, giving to an agent, removing."""

import json
import logging

import pytest
from botocore.exceptions import ClientError
from test_crew import call, d, recruit  # noqa: F401

import crew_dev
from devops_agent_lambdas import accounts, cases
from devops_agent_lambdas.crew import tools

GAME = "devops-agent-demo-app"
URL = "https://docs.example.com/mcp/team-a-3f9c"
KEY = "read-key-51515151"
AUTH = {"kind": "bearer", "token": KEY}
READS = ["list_spaces", "read_page", "search_pages"]


def get(path):
    status, body, _ = call("GET", path)
    assert status == 200, body
    return body


def connect(**more):
    return call("POST", "/api/tools", {"name": "Team docs", "url": URL, "auth": AUTH, "tools": READS, **more})[:2]


def ready(*tools, name="Pixel", repos=(GAME,)):
    """A started agent that uses these tool servers."""
    agent = recruit(name, repos)
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", {"repos": list(repos), "tools": list(tools)})
    assert status == 200, body
    return body


def error(op="X", code="ValidationException"):
    return ClientError({"Error": {"Code": code, "Message": f"about {URL} and {KEY}"}}, op)


def links(d):  # noqa: F811
    return {a["serviceId"]: a["configuration"]["mcpserver"] for a in d["devops"].associations if "mcpserver" in a["configuration"]}


# --- looking and connecting --------------------------------------------------------------------

def test_a_look_stores_nothing(d):  # noqa: F811
    status, body, _ = call("POST", "/api/tools/look", {"url": URL, "auth": AUTH})
    assert status == 200 and [t["name"] for t in body["tools"]] == ["search_pages", "read_page", "list_spaces"]
    assert body["leftOut"] == 4 and body["serverName"] == "docs"
    assert not d["store"].list("TOOL") and not d["devops"].names() and not get("/api/history")["lines"]


def test_connecting_registers_the_server_with_its_key_and_our_tag(d):  # noqa: F811
    status, body = connect()
    assert status == 201
    tool = body["tool"]
    assert (tool["name"], tool["host"], tool["leftOut"], tool["state"], tool["agents"], tool["here"]) == ("Team docs", "docs.example.com", 4, "ok", [], True)
    made = next(kw for name, kw in d["devops"].calls if name == "register_service")
    assert made == {"service": "mcpserver", "tags": {"devops-agent-crew": "acme-pilot"}, "serviceDetails": {"mcpserver": {
        "name": "Team-docs", "endpoint": URL, "authorizationConfig": {"bearerToken": {"tokenName": "crew-room", "tokenValue": KEY}}}}}
    assert get("/api/tools") == {"tools": [tool], "problem": ""}
    assert get("/api/board")["tools"] == [{"id": tool["id"], "name": "Team docs", "host": "docs.example.com", "count": 3}]
    assert [x["what"] for x in get("/api/history")["lines"]] == ["the tool server Team docs"]


def test_a_key_in_a_header_of_its_own(d):  # noqa: F811
    status, _ = connect(url="https://metrics.example.com/mcp", auth={"kind": "header", "header": "X-Api-Key", "value": KEY}, tools=["query_metrics"])
    made = next(kw for name, kw in d["devops"].calls if name == "register_service")["serviceDetails"]["mcpserver"]
    assert status == 201 and made["authorizationConfig"] == {"apiKey": {"apiKeyName": "crew-room", "apiKeyValue": KEY, "apiKeyHeader": "X-Api-Key"}}
    assert all(h["X-Api-Key"] == KEY and "Authorization" not in h for _, h, _ in d["tool_servers"].calls)


@pytest.mark.parametrize("name", ["create_page", "delete_page", "send_comment", "odd", "made-up"])
def test_a_tool_that_does_not_only_read_is_refused_even_when_asked_for(d, name):  # noqa: F811
    status, body = connect(tools=[*READS, name])
    assert status == 409 and "only read" in body["error"]
    assert "register_service" not in d["devops"].names() and not d["store"].list("TOOL")


def test_a_tool_that_stopped_saying_it_reads_is_refused(d):  # noqa: F811
    call("POST", "/api/tools/look", {"url": URL, "auth": AUTH})
    d["tool_servers"].tools["docs.example.com"] = [{**t, "annotations": {}} for t in d["tool_servers"].tools["docs.example.com"]]
    assert connect()[0] == 409 and not d["store"].list("TOOL")


@pytest.mark.parametrize("change", [
    {"url": ""}, {"url": "http://docs.example.com"}, {"url": "https://docs.example.com:8080/"}, {"url": "https://me:pw@docs.example.com/"},
    {"url": "https://docs.example.com/a b"}, {"url": 7}, {"url": "https://docs.example.com/#x"}, {"url": "https://[::1]/"}, {"url": URL + "x" * 2048},
    {"auth": None}, {"auth": {"kind": "oauth"}}, {"auth": {"kind": "bearer", "token": "a b"}}, {"auth": {"kind": "bearer", "token": "a\r\nX: 1"}},
    {"auth": {"kind": "header", "header": "Host", "value": "x"}}, {"auth": {"kind": "header", "header": "X Y", "value": "x"}},
    {"auth": {"kind": "header", "header": "X-Key", "value": "a\nb"}}, {"auth": {"kind": "header", "header": "X-Key", "value": ""}},
    {"name": ""}, {"name": "x" * 41}, {"name": None}, {"tools": []}, {"tools": "all"}, {"tools": [1]}])
def test_what_is_typed_wrong_is_refused_before_anything_is_called(d, change):  # noqa: F811
    status, body = connect(**change)
    assert status == 400 and body["error"] and not d["tool_servers"].calls and not d["devops"].names()


def test_the_same_address_is_connected_once(d):  # noqa: F811
    assert connect()[0] == 201
    status, body = connect(name="Again", url="https://DOCS.example.com/mcp/team-a-3f9c/")
    assert status == 409 and body["error"] == "This one is already connected."
    assert d["devops"].names().count("register_service") == 1


def test_two_servers_with_one_name_get_two_names_in_aws(d):  # noqa: F811
    connect()
    assert connect(url="https://docs.example.com/other")[0] == 201
    names = [s["name"] for s in d["devops"].tool_servers.values()]
    assert names[0] == "Team-docs" and names[1].startswith("Team-docs-") and [t["name"] for t in get("/api/tools")["tools"]] == ["Team docs"] * 2


def test_a_sign_in_window_is_refused_before_anything_is_stored(d):  # noqa: F811
    status, body = connect(url="https://signin.example.com/mcp")
    assert status == 400 and "sign-in window" in body["error"] and "register_service" not in d["devops"].names()
    d["devops"].more_steps = True  # AWS finds out, not we
    status, body = connect()
    assert status == 400 and body["error"] == "This server opens a sign-in window. That is not supported yet."
    assert not d["store"].list("TOOL") and not d["devops"].tool_servers


def test_a_server_aws_gave_an_id_before_the_sign_in_is_taken_out_again(d, monkeypatch):  # noqa: F811
    real = d["devops"].register_service
    monkeypatch.setattr(d["devops"], "register_service", lambda **kw: {**real(**kw), "additionalStep": {"oauth": {"authorizationUrl": "https://x"}}})
    assert connect()[0] == 400 and not d["devops"].tool_servers


@pytest.mark.parametrize("url,words", [("https://internal.example.com/", "public internet"), ("https://nowhere.example.com/", "did not answer")])
def test_a_server_we_cannot_ask_is_not_connected(d, url, words):  # noqa: F811
    status, body = connect(url=url)
    assert status == 400 and words in body["error"] and not d["devops"].tool_servers


def test_a_row_that_cannot_be_stored_takes_the_server_out_again(d, monkeypatch):  # noqa: F811
    def broken(*args, **kw):
        raise error("TransactWriteItems", "InternalServerError")
    with monkeypatch.context() as m:
        m.setattr(cases, "save", broken)
        assert connect()[0] == 502 and not d["devops"].tool_servers
        d["devops"].fail_on = "deregister_service"
        assert connect()[0] == 502
    d["devops"].fail_on = None
    (left,) = get("/api/tools")["tools"]  # it shows, and can be finished
    assert left["state"] == "unfinished"
    status, body, _ = call("PUT", f"/api/tools/{left['id']}", {"auth": AUTH, "tools": ["read_page"]})
    assert status == 200 and body["tool"]["state"] == "ok"


@pytest.mark.parametrize("code,status", [("ConflictException", 409), ("ServiceQuotaExceededException", 409), ("AccessDeniedException", 502),
                                         ("ValidationException", 502), ("ThrottlingException", 502)])
def test_what_aws_refuses_is_said_without_the_key(d, monkeypatch, caplog, code, status):  # noqa: F811
    def refuse(**kw):
        raise error("RegisterService", code)
    monkeypatch.setattr(d["devops"], "register_service", refuse)
    with caplog.at_level(logging.DEBUG):
        got, body = connect()
    assert got == status and KEY not in body["error"] + caplog.text and URL not in body["error"] + caplog.text


def test_no_answer_history_or_log_holds_the_key_or_the_whole_address(d, caplog):  # noqa: F811
    with caplog.at_level(logging.DEBUG):
        said = [call("POST", "/api/tools/look", {"url": URL, "auth": AUTH}), connect()]
        service = said[1][1]["tool"]["id"]
        agent = ready(service)
        d["devops"].fail_on = "associate_service"
        said += [call("PUT", f"/api/tools/{service}", {"auth": AUTH, "tools": ["read_page"]}), call("PUT", f"/api/tools/{service}", {"auth": {"kind": "bearer", "token": "wrong" + KEY}, "tools": READS})]
        d["devops"].fail_on = None
        said += [get("/api/tools"), get("/api/board"), get("/api/setup"), agent, call("DELETE", f"/api/tools/{service}"), get("/api/history")]
    everything = json.dumps([said, list(d["store"].items.values())], default=str) + caplog.text
    assert KEY not in everything and "team-a-3f9c" not in everything and "docs.example.com" in everything


# --- servers from the console --------------------------------------------------------------------

def test_a_server_from_the_console_is_finished_with_its_key(d):  # noqa: F811
    d["devops"].add_tool_server("svc-console", "wiki", "https://docs.example.com/wiki", "api-key")
    (shown,) = get("/api/tools")["tools"]
    assert (shown["state"], shown["name"], shown["host"], shown["tools"]) == ("unfinished", "wiki", "docs.example.com", [])
    assert get("/api/board")["tools"] == []  # no agent can have it yet
    status, body, _ = call("POST", "/api/tools/svc-console/look", {"auth": AUTH})
    assert status == 200 and len(body["tools"]) == 3 and "/wiki" not in json.dumps(body) and not d["store"].list("TOOL")
    status, body, _ = call("PUT", "/api/tools/svc-console", {"auth": {"kind": "header", "header": "X-Key", "value": KEY}, "tools": ["read_page"]})
    assert status == 200 and body["tool"]["state"] == "ok" and body["later"] == []
    assert shown["here"] is False and body["tool"]["here"] is False  # its key can only be changed in the console
    assert d["tool_servers"].calls[-1][0] == "https://docs.example.com/wiki"


@pytest.mark.parametrize("how", ["oauth-3lo", "oauth-client-credentials", "custom-headers"])
def test_a_console_server_with_another_sign_in_is_not_supported(d, how):  # noqa: F811
    d["devops"].add_tool_server("svc-console", "wiki", "https://docs.example.com/wiki", how)
    (shown,) = get("/api/tools")["tools"]
    assert (shown["state"], shown["problem"]) == ("unsupported", "Not supported here yet")
    status, body, _ = call("PUT", "/api/tools/svc-console", {"auth": AUTH, "tools": ["read_page"]})
    assert status == 409 and not d["tool_servers"].calls
    assert call("POST", "/api/tools/svc-console/look", {"auth": AUTH})[0] == 409
    status, body, _ = call("DELETE", "/api/tools/svc-console")
    assert status == 409 and "AWS console" in body["error"] and "svc-console" in d["devops"].tool_servers


def test_a_finished_console_server_is_only_forgotten_here(d):  # noqa: F811
    d["devops"].add_tool_server("svc-console", "wiki", "https://docs.example.com/wiki")
    call("PUT", "/api/tools/svc-console", {"auth": AUTH, "tools": ["read_page"]})
    ready("svc-console")
    assert call("DELETE", "/api/tools/svc-console")[1] == {"ok": True, "inConsole": True}
    assert not links(d) and not d["store"].list("TOOL") and get("/api/tools")["tools"][0]["state"] == "unfinished"


def test_only_a_tool_server_can_be_changed_or_removed(d):  # noqa: F811
    for service in ("svc-slack", "svc-github", "nope"):
        assert call("PUT", f"/api/tools/{service}", {"auth": AUTH, "tools": READS})[0] == 404
        assert call("POST", f"/api/tools/{service}/look", {"auth": AUTH})[0] == 404
        assert call("DELETE", f"/api/tools/{service}")[0] == 404
    assert "deregister_service" not in d["devops"].names()


def test_the_list_is_there_when_aws_does_not_answer(d):  # noqa: F811
    service = connect()[1]["tool"]["id"]
    d["devops"].fail_on = "list_services"
    body = get("/api/tools")
    assert body["problem"] == "We could not look just now. Try again." and body["tools"][0]["state"] == "ok"
    assert call("PUT", f"/api/tools/{service}", {"auth": AUTH, "tools": READS})[0] == 502
    d["devops"].fail_on = None
    d["devops"].tool_servers.clear()  # somebody removed it in the console
    assert get("/api/tools")["tools"][0]["state"] == "problem"
    assert call("DELETE", f"/api/tools/{service}")[0] == 200 and get("/api/tools")["tools"] == []


# --- one agent's choice ---------------------------------------------------------------------------

def test_an_agent_gets_only_the_chosen_tools_all_marked_as_reading(d):  # noqa: F811
    service = connect(tools=["search_pages", "read_page"])[1]["tool"]["id"]
    agent = ready(service)
    assert agent["tools"] == [{"id": service, "state": "ok", "problem": ""}]
    assert links(d) == {service: {"tools": ["read_page", "search_pages"], "toolDetails": [
        {"name": "read_page", "toolClassification": "READ_ONLY"}, {"name": "search_pages", "toolClassification": "READ_ONLY"}]}}
    assert get("/api/tools")["tools"][0]["agents"] == [agent["id"]]
    before = d["devops"].names().count("associate_service")
    call("PUT", f"/api/agents/{agent['id']}", {"orders": "Be kind."})  # a save without tools leaves them
    assert get("/api/board")["agents"][0]["tools"] == agent["tools"] and d["devops"].names().count("associate_service") == before
    assert call("PUT", f"/api/agents/{agent['id']}", {"tools": []})[1]["tools"] == [] and not links(d)
    assert [x["what"] for x in get("/api/history")["lines"]].count("the other tools of Pixel") == 2


def test_a_save_from_an_old_screen_writes_nothing(d):  # noqa: F811
    service = connect()[1]["tool"]["id"]
    agent = ready()
    calls = len(d["devops"].calls)
    status, _, _ = call("PUT", f"/api/agents/{agent['id']}", {"tools": [service], "revision": agent["revision"] - 1})
    assert status == 409 and not d["store"].get("AGENT", agent["id"]).get("tools") and len(d["devops"].calls) == calls


@pytest.mark.parametrize("tools,status", [("all", 400), ([1], 400), ([f"svc-{i}" for i in range(11)], 400), (["svc-gone"], 409), (["svc-slack"], 409)])
def test_a_wrong_choice_is_refused(d, tools, status):  # noqa: F811
    agent = ready()
    assert call("PUT", f"/api/agents/{agent['id']}", {"tools": tools})[0] == status


def test_a_tool_that_does_not_link_never_fails_the_start(d):  # noqa: F811
    service = connect()[1]["tool"]["id"]
    agent = recruit()
    real = d["devops"].associate_service

    def refuse(**kw):
        if "mcpserver" in kw["configuration"]:
            raise error("AssociateService")
        return real(**kw)
    d["devops"].associate_service = refuse
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", {"repos": [GAME], "tools": [service]})
    assert status == 200 and body["status"] == "ready" and body["webhook"] and body["tools"][0]["state"] == "problem"
    assert accounts.outside(agent["id"], "")
    d["devops"].associate_service = real
    assert call("PUT", f"/api/agents/{agent['id']}", {})[1]["tools"][0]["state"] == "ok"  # Try again


def test_another_choice_of_tools_reaches_the_agents_that_use_them(d):  # noqa: F811
    service = connect()[1]["tool"]["id"]
    ready(service)
    status, body, _ = call("PUT", f"/api/tools/{service}", {"auth": AUTH, "tools": ["read_page"]})
    assert status == 200 and body["later"] == [] and links(d)[service]["tools"] == ["read_page"]
    assert len([a for a in d["devops"].associations if a["serviceId"] == service]) == 1


def test_an_agent_that_is_starting_picks_the_change_up_itself(d, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tools, "BUSY_WAIT", 0)
    service = connect()[1]["tool"]["id"]
    agent = ready(service)
    d["store"].set_fields("AGENT", agent["id"], {"applying": d["now_ms"]()})
    assert call("PUT", f"/api/tools/{service}", {"auth": AUTH, "tools": ["read_page"]})[1]["later"] == ["Pixel"]
    status, body, _ = call("DELETE", f"/api/tools/{service}")
    assert status == 409 and "Pixel is starting up" in body["error"] and d["store"].get("TOOL", service)
    d["store"].release("AGENT", agent["id"], "applying")
    call("PUT", f"/api/agents/{agent['id']}", {})
    assert links(d)[service]["tools"] == ["read_page"]


@pytest.mark.parametrize("by", ["the tool", "the agent"])
def test_an_agent_that_was_busy_shows_the_old_list_until_it_has_the_new_one(d, monkeypatch, by):  # noqa: F811
    monkeypatch.setattr(tools, "BUSY_WAIT", 0)
    service = connect()[1]["tool"]["id"]
    agent = ready(service)
    d["store"].set_fields("AGENT", agent["id"], {"applying": d["now_ms"]()})
    status, body, _ = call("PUT", f"/api/tools/{service}", {"auth": AUTH, "tools": ["read_page"]})
    assert status == 200 and body["later"] == ["Pixel"] and body["tool"]["state"] == "problem"
    d["store"].release("AGENT", agent["id"], "applying")
    step = lambda: next(s for s in get("/api/setup")["steps"] if s["id"] == "tools")  # noqa: E731
    (shown,) = get("/api/tools")["tools"]
    assert links(d)[service]["tools"] == READS and shown["state"] == "problem"
    assert shown["problem"] == "Pixel still has the old list. Press Change and save it again."
    assert step()["state"] == "problem" and "Pixel still has the old list" in step()["help"]
    if by == "the tool":
        assert call("PUT", f"/api/tools/{service}", {"auth": AUTH, "tools": ["read_page"]})[1]["later"] == []
    else:
        assert call("PUT", f"/api/agents/{agent['id']}", {})[0] == 200
    assert links(d)[service]["tools"] == ["read_page"]
    assert get("/api/tools")["tools"][0]["state"] == "ok" and step()["state"] == "done"


def test_an_agent_that_starts_for_the_first_time_has_no_old_list(d, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tools, "BUSY_WAIT", 0)
    service = connect()[1]["tool"]["id"]
    agent = recruit("Pixel")
    d["store"].set_fields("AGENT", agent["id"], {"tools": [service], "applying": d["now_ms"]()})
    body = call("PUT", f"/api/tools/{service}", {"auth": AUTH, "tools": ["read_page"]})[1]
    assert body["later"] == [] and body["tool"]["state"] == "ok"


def test_a_change_waits_for_an_agent_that_is_busy_for_a_moment(d, monkeypatch):  # noqa: F811
    service = connect()[1]["tool"]["id"]
    agent = ready(service)
    d["store"].set_fields("AGENT", agent["id"], {"applying": d["now_ms"]()})
    monkeypatch.setattr(tools.time, "sleep", lambda seconds: d["store"].release("AGENT", agent["id"], "applying"))
    body = call("PUT", f"/api/tools/{service}", {"auth": AUTH, "tools": ["read_page"]})[1]
    assert body["later"] == [] and body["tool"]["state"] == "ok" and links(d)[service]["tools"] == ["read_page"]


# --- removing -------------------------------------------------------------------------------------

def test_removing_takes_it_off_every_agent_and_out_of_aws(d):  # noqa: F811
    service = connect()[1]["tool"]["id"]
    agent = ready(service)
    draft = recruit("Draft", ())
    d["store"].set_fields("AGENT", draft["id"], {"tools": [service]})  # chosen, never started
    assert call("DELETE", f"/api/tools/{service}")[1] == {"ok": True, "inConsole": False}
    assert not links(d) and not d["devops"].tool_servers and not d["store"].list("TOOL")
    now = {a["id"]: a for a in get("/api/board")["agents"]}
    assert not now[agent["id"]]["tools"] and not now[draft["id"]]["tools"] and now[agent["id"]]["revision"] > agent["revision"]
    names = d["devops"].names()
    assert len(names) - names[::-1].index("disassociate_service") < names.index("deregister_service") + 1
    assert not accounts.outside(agent["id"], "")
    assert call("DELETE", f"/api/tools/{service}")[0] == 404


@pytest.mark.parametrize("fails,words", [("disassociate_service", "take it off Pixel"), ("deregister_service", "AWS did not remove it")])
def test_a_removal_that_stops_half_way_can_be_tried_again(d, fails, words):  # noqa: F811
    service = connect()[1]["tool"]["id"]
    agent = ready(service)
    d["devops"].fail_on = fails
    status, body, _ = call("DELETE", f"/api/tools/{service}")
    assert status == 502 and words in body["error"]
    (shown,) = get("/api/tools")["tools"]
    assert shown["state"] == "problem" and "Try again" in shown["problem"]
    assert accounts.outside(agent["id"], "") == (fails == "disassociate_service")  # as long as AWS has the link
    d["devops"].fail_on = None
    assert call("DELETE", f"/api/tools/{service}")[0] == 200 and not links(d) and not d["devops"].tool_servers


# --- its fixes wait for a person ------------------------------------------------------------------

def test_the_project_says_that_its_fixes_wait(d, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CODE_FIXES", "true")
    monkeypatch.setenv("CODE_FIX_AUTO_MERGE", "true")
    service = connect()[1]["tool"]["id"]
    agent = ready()
    assert get("/api/board")["repos"][0]["waitsForPerson"] is False
    assert call("PUT", f"/api/repos/{GAME}/policy", {"policy": "auto"})[1]["waitsForPerson"] is False
    call("PUT", f"/api/agents/{agent['id']}", {"tools": [service]})
    repo = get("/api/board")["repos"][0]
    assert repo["waitsForPerson"] is True and repo["policy"] == "auto"  # the choice itself stays
    assert call("PUT", f"/api/repos/{GAME}/policy", {"policy": "auto"})[1]["waitsForPerson"] is True


def test_when_we_cannot_tell_fixes_wait(d, monkeypatch):  # noqa: F811
    agent = ready()
    assert not accounts.outside(agent["id"], "") and not accounts.outside("", "") and accounts.outside("gone", "")

    def broken():
        raise error("GetItem", "InternalServerError")
    monkeypatch.setattr(accounts, "db", broken)
    assert accounts.outside(agent["id"], "")


# --- Setup ----------------------------------------------------------------------------------------

def test_the_step_in_setup(d):  # noqa: F811
    def step():
        return next(s for s in get("/api/setup")["steps"] if s["id"] == "tools")
    assert (step()["state"], step()["data"]) == ("todo", {"names": []})
    service = connect()[1]["tool"]["id"]
    assert (step()["state"], step()["proof"], step()["data"]) == ("done", "Agents can read Team docs", {"names": ["Team docs"]})
    d["store"].set_fields("TOOL", service, {"problem": "AWS did not remove it. Try again."})
    assert step()["state"] == "problem"


def test_the_simulated_aws_refuses_what_boto3_or_aws_would(d):  # noqa: F811
    from botocore.exceptions import ParamValidationError
    with pytest.raises(ParamValidationError):
        crew_dev.check_shape("register_service", {"service": "mcpserver", "serviceDetails": {"mcpserver": {"name": "x"}}}, patterns=True)
    with pytest.raises(ClientError):
        crew_dev.check_shape("associate_service", {"agentSpaceId": "space-1", "serviceId": "s", "configuration": {"mcpserver": {
            "tools": ["a.b"], "toolDetails": [{"name": "a.b", "toolClassification": "READ_ONLY"}]}}}, patterns=True)


def test_a_tool_that_came_and_went_during_an_investigation_still_counts(d, monkeypatch):  # noqa: F811
    service = connect()[1]["tool"]["id"]
    agent = ready()
    began = int(cases.time.time())
    assert not accounts.outside(agent["id"], "", since=began)
    call("PUT", f"/api/agents/{agent['id']}", {"tools": [service]})
    call("PUT", f"/api/agents/{agent['id']}", {"tools": []})
    assert not links(d) and accounts.outside(agent["id"], "", since=began)
    assert not accounts.outside(agent["id"], "") and not accounts.outside(agent["id"], "", since=began + 3600)


def test_an_agent_can_use_500_tools_over_all_its_servers(d):  # noqa: F811
    one, two = connect()[1]["tool"]["id"], "svc-big"
    names = [{"name": f"t{n}", "title": f"t{n}"} for n in range(500)]
    row = {**d["store"].get("TOOL", one), "sk": two, "name": "Big", "tools": names[:498]}
    d["store"].put("TOOL", two, {k: v for k, v in row.items() if k not in ("pk", "sk")})
    agent = ready()
    count = len(d["store"].get("TOOL", one)["tools"])
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", {"tools": [one, two]})
    assert status == 400 and f"have {498 + count} together" in body["error"]
    d["store"].set_fields("TOOL", two, {"tools": names[:500 - count]})
    assert call("PUT", f"/api/agents/{agent['id']}", {"tools": [one, two]})[0] == 200
    d["store"].set_fields("TOOL", two, {"tools": names[:499]})
    status, body, _ = call("PUT", f"/api/tools/{one}", {"auth": AUTH, "tools": READS})
    assert status == 409 and "Pixel would have" in body["error"]
