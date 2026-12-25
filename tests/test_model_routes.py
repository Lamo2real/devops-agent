"""The crew room's part of the model choice: list, choice on an agent, chat, Setup and the board.

models.py and model_limits.py are pretended here, by the names and answers in fixtures/model_contract.json.
"""

import json
import os
import sys
import time
import types
from pathlib import Path

import pytest

from devops_agent_lambdas.crew import app, model_routes
from test_crew import call, d, recruit  # noqa: F401 - d is the fixture

CONTRACT = json.loads((Path(__file__).parent / "fixtures" / "model_contract.json").read_text())
SONNET, OPUS, NOVA = "eu.anthropic.claude-sonnet-5-5", "global.anthropic.claude-opus-5-6", "eu.amazon.nova-pro-v1:0"
PROJECT = "devops-agent-demo-app"
DAY = 24 * 3600 * 1000


def example(method, path, case):
    route = next(r for r in CONTRACT["routes"] if r["method"] == method and r["path"] == path)
    return next(r for r in route["responses"] if r["case"] == case)


def shape(value):
    """The fields and the kinds of their values, all the way down."""
    if isinstance(value, dict):
        return {k: shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    return type(value).__name__


def line(model, name, company, where="geo", **more):
    return {"id": model, "baseId": model, "name": name, "company": company, "where": where,
            "whereText": CONTRACT["list"]["whereText"]["world"] if where == "world" else "Stays in the EU",
            "legacy": False, "legacyAt": 0, "endsAt": 0, **more}


def pretend_models(store):
    fake = types.ModuleType("devops_agent_lambdas.models")
    fake.LASTING = frozenset(CONTRACT["codes"]["lasting"])
    fake.text_of = lambda code: tuple(CONTRACT["codes"]["texts"][code][k] for k in ("text", "step")) if code else ("", "")
    fake.stored = lambda: store.get("SETTING", "models") or {
        "models": [], "notHere": [], "refreshedAt": 0, "refreshingAt": 0, "problem": "", "allowGlobal": None}
    fake.find = lambda model: next((m for m in fake.stored()["models"] if m["id"] == model), None)

    def state_of(row, now):
        row = row or {}
        status = row.get("status") or "unchecked"
        if row.get("stoppedAt"):
            status = "stopped"
        elif row.get("checkingAt", 0) > now - 90_000:
            status = "checking"
        elif status == "ready" and row["checkedAt"] < now - 7 * DAY:
            status = "unchecked"
        return {"status": status, "code": row.get("code", ""), "checkedAt": row.get("checkedAt", 0)}

    def public(m, row, now, per_day):
        got = state_of(row, now)
        known = m["name"] == "Claude Sonnet 5.5"
        text, step = fake.text_of(got["status"]) if got["status"] in CONTRACT["codes"]["texts"] else ("", "")
        return {**{k: m[k] for k in ("id", "name", "company", "where", "whereText", "legacy", "legacyAt", "endsAt")}, **got,
                "figure": CONTRACT["characters"]["companies"][m["company"].lower()], "outfit": 2, "about": "A text model.",
                "price": "medium" if known else "unknown", "mostPerDay": per_day // 1_000_000 * 3 if known else None,
                "statusText": text, "step": step, "investigates": False, "fixes": False, "suggested": known, **({"other": True} if m.get("other") else {})}

    def claim(pk, sk, flag, now, stale):
        if (store.get(pk, sk) or {}).get(flag, 0) > now - stale:
            return False
        store.upsert(pk, sk, {flag: now})
        return True

    fake.state = lambda model, now: state_of(store.get("MODEL", model), now)
    fake.public = public
    fake.claim_check = lambda model, now: claim("MODEL", model, "checkingAt", now, 90_000)
    fake.claim_refresh = lambda now: claim("SETTING", "models", "refreshingAt", now, 120_000)
    return fake


@pytest.fixture()
def off(d, monkeypatch):  # noqa: F811
    """The crew room as it is by default: no switch."""
    limits = types.ModuleType("devops_agent_lambdas.model_limits")
    limits.per_day = lambda: int(os.environ["MODEL_TOKENS_PER_DAY"])
    monkeypatch.setitem(sys.modules, "devops_agent_lambdas.models", pretend_models(d["store"]))
    monkeypatch.setitem(sys.modules, "devops_agent_lambdas.model_limits", limits)
    os.environ.pop("MODEL_FUNCTION_NAME", None)
    apply = d["crew"].apply
    d["applied"] = []  # a deploy of something that is up to date asks AWS nothing, so deploys are counted here
    monkeypatch.setattr(d["crew"], "apply", lambda *given: d["applied"].append(given) or apply(*given))
    d["asked"] = []
    d["invoke_model"] = d["asked"].append
    return d


@pytest.fixture()
def on(off):
    os.environ.update(MODEL_FUNCTION_NAME="acme-pilot-model", MODELS_ALLOW_GLOBAL="false", MODEL_TOKENS_PER_DAY="5000000")
    off["store"].put("SETTING", "models", {
        "refreshedAt": 1766570400000, "refreshingAt": 0, "problem": "",
        "notHere": [{"company": "Google", "name": "Gemini", "why": "AWS does not offer it."}],
        "models": [line(NOVA, "Nova Pro", "Amazon"), line(SONNET, "Claude Sonnet 5.5", "Anthropic"),
                   line(OPUS, "Claude Opus 5.6", "Anthropic", where="world")]})
    for model in (SONNET, NOVA, OPUS):
        checked(off, model)
    return off


def now_ms():
    return int(time.time() * 1000)


def checked(deps, model, **row):
    deps["store"].put("MODEL", model, {"status": "ready", "code": "", "checkedAt": now_ms(), "checkingAt": 0, "stoppedAt": 0, **row})


def relist(deps, model, **fields):
    stored = deps["store"].get("SETTING", "models")
    models = [{**m, **fields} if m["id"] == model else m for m in stored["models"]]
    deps["store"].upsert("SETTING", "models", {"models": models})


def started():
    agent = recruit()
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", {"repos": [PROJECT]})
    assert status == 200 and body["status"] == "ready"
    return body


@pytest.mark.parametrize("made_with, setting, current", [
    (False, "true", False), (True, "false", False), (True, "true", True), (False, "false", True), (None, "true", True)])
def test_a_list_made_with_another_setting_counts_as_old(on, made_with, setting, current):
    """The page asks for a new list by itself when refreshedAt is long ago."""
    os.environ["MODELS_ALLOW_GLOBAL"] = setting
    if made_with is not None:  # a list stored before this field existed does not have it
        on["store"].upsert("SETTING", "models", {"allowGlobal": made_with})
    status, body, _ = call("GET", "/api/models")
    assert status == 200 and body["allowGlobal"] is (setting == "true")
    assert body["refreshedAt"] == (1766570400000 if current else 0)


def save(agent, **data):
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", data)
    return status, body


def deploys(deps):
    return len(deps["applied"])


# --- the switch is off -----------------------------------------------------------------------

def test_off_nothing_but_the_board_flag_shows(off):
    agent = started()
    assert "model" not in agent and "does" not in agent
    assert call("GET", "/api/board")[1]["models"] is False
    assert "models" not in call("GET", "/api/setup")[1]
    assert model_routes.setup_step(off) is None
    want = example("GET", "/api/models", "off")
    assert call("GET", "/api/models")[:2] == (want["status"], want["body"])


@pytest.mark.parametrize("path", ["/api/models/refresh", "/api/models/check"])
def test_off_nothing_can_be_asked(off, path):
    want = example("POST", path, "the switch is off")
    assert call("POST", path, {"id": SONNET})[:2] == (want["status"], want["body"])
    assert off["asked"] == []


def test_off_a_model_cannot_be_chosen_but_aws_can(off):
    agent = started()
    status, body = save(agent, model=SONNET)
    assert (status, body["code"]) == (409, "off")
    off["store"].set_fields("AGENT", agent["id"], {"model": SONNET, "modelName": "Claude Sonnet 5.5"})
    assert save(agent, name="Bo", model=SONNET)[0] == 200  # the stored choice stays and is in nobody's way
    assert off["store"].get("AGENT", agent["id"])["model"] == SONNET
    assert save(agent, model="")[0] == 200
    assert off["store"].get("AGENT", agent["id"])["model"] == ""


def test_off_chat_goes_to_aws_also_with_a_stored_model(off):
    agent = started()
    off["store"].set_fields("AGENT", agent["id"], {"model": SONNET})
    assert call("POST", f"/api/agents/{agent['id']}/messages", {"text": "Hello"})[0] == 202
    assert off["asked"] == [] and "send_message" in off["devops"].names()


# --- the list --------------------------------------------------------------------------------

def test_the_list_has_the_fields_of_the_contract(on):
    day = time.strftime("%Y-%m-%d", time.gmtime())
    on["store"].put("COUNT", f"{day}#model-tokens", {"used": 123456, "chat": 23456})
    status, body, _ = call("GET", "/api/models")
    want = example("GET", "/api/models", "on")["body"]
    assert status == 200 and set(body) == set(want)
    assert {k: shape(v) for k, v in body.items() if k != "models"} == {k: shape(v) for k, v in want.items() if k != "models"}
    assert set(body["models"][0]) == set(want["models"][0])
    assert body["tokens"] == want["tokens"]
    assert [m["name"] for m in body["models"]] == ["Claude Sonnet 5.5", "Nova Pro"]  # our suggestion first
    assert body["companies"] == [{"name": "Amazon", "count": 1}, {"name": "Anthropic", "count": 1}]


def test_worldwide_models_need_their_own_switch(on):
    assert call("POST", "/api/models/check", {"id": OPUS})[0] == 400
    os.environ["MODELS_ALLOW_GLOBAL"] = "true"
    body = call("GET", "/api/models")[1]
    assert body["allowGlobal"] is True and OPUS in [m["id"] for m in body["models"]]


def test_a_retired_model_is_listed_only_while_an_agent_uses_it(on):
    relist(on, NOVA, legacy=True, legacyAt=1, endsAt=2)
    assert NOVA not in [m["id"] for m in call("GET", "/api/models")[1]["models"]]
    agent = started()
    on["store"].set_fields("AGENT", agent["id"], {"model": NOVA, "modelName": "Nova Pro"})
    assert NOVA in [m["id"] for m in call("GET", "/api/models")[1]["models"]]


def test_a_route_that_is_not_the_nearest_any_more_stays_with_its_agent_only(on):
    agent = started()
    relist(on, SONNET, other=True)
    assert save(agent, model=SONNET) == (400, refused("model is not a text, not in the list or hidden"))
    on["store"].set_fields("AGENT", agent["id"], {"model": SONNET, "modelName": "Claude Sonnet 5.5"})
    assert save(agent, model=SONNET, orders="Be short.")[0] == 200
    shown = {m["id"]: m for m in call("GET", "/api/models")[1]["models"]}
    assert shown[SONNET]["other"] is True  # the page hides it from the other agents
    assert call("POST", "/api/models/check", {"id": SONNET})[0] == 202
    on["store"].set_fields("AGENT", agent["id"], {"model": ""})
    assert SONNET not in [m["id"] for m in call("GET", "/api/models")[1]["models"]]


def test_the_list_says_when_the_bootstrap_is_missing(on):
    on["store"].put("SETTING", "models", {"models": [], "notHere": [], "refreshedAt": 0, "refreshingAt": 0, "problem": "needs-permissions"})
    want = example("GET", "/api/models", "the bootstrap has not run")
    assert call("GET", "/api/models")[:2] == (200, want["body"])
    line_ = call("GET", "/api/setup")[1]["models"]
    assert line_ == {"state": "warn", "help": CONTRACT["setupStep"]["states"]["warn"]}


def test_it_reads_code_only_with_code_fixes_and_a_working_key(on):
    os.environ["CODE_FIXES"] = "true"
    assert call("GET", "/api/models")[1]["readsCode"] is False  # no key in the secret yet
    app._GITHUB.clear()
    on["secrets"].secrets[os.environ["GITHUB_SECRET_ARN"]] = {"value": json.dumps({"token": "dev-github-token"}), "tags": []}
    assert call("GET", "/api/models")[1]["readsCode"] is True
    os.environ["CODE_FIXES"] = "false"
    assert call("GET", "/api/models")[1]["readsCode"] is False


def test_refresh_and_check_run_once_at_a_time(on):
    want = example("POST", "/api/models/refresh", "started, or already running")
    for _ in range(2):
        assert call("POST", "/api/models/refresh")[:2] == (want["status"], want["body"])
    assert call("GET", "/api/models")[1]["refreshing"] is True
    want = example("POST", "/api/models/check", "started, or already running")
    for _ in range(2):
        assert call("POST", "/api/models/check", {"id": SONNET})[:2] == (want["status"], want["body"])
    assert on["asked"] == [{"refresh": True}, {"check": SONNET}]


def test_a_refresh_that_never_ended_is_not_running_for_ever(on):
    on["store"].upsert("SETTING", "models", {"refreshingAt": now_ms() - 121_000})
    assert call("GET", "/api/models")[1]["refreshing"] is False


@pytest.mark.parametrize("path, body", [("/api/models/refresh", {}), ("/api/models/check", {"id": SONNET})])
def test_when_the_model_lambda_cannot_be_reached_the_next_press_tries_again(on, path, body):
    def broken(payload):
        raise RuntimeError("no answer")
    on["invoke_model"] = broken
    assert call("POST", path, body)[0] == 500
    on["invoke_model"] = on["asked"].append
    assert call("POST", path, body)[0] == 202 and len(on["asked"]) == 1


@pytest.mark.parametrize("model", ["nobody.knows-it", "", None, 7, ["x"]])
def test_only_a_listed_model_is_checked(on, model):
    want = example("POST", "/api/models/check", "not in the list")
    assert call("POST", "/api/models/check", {"id": model})[:2] == (want["status"], want["body"])
    assert on["asked"] == []


def test_the_routes_need_a_sign_in_and_the_right_method(on):
    assert call("GET", "/api/models", token=None)[0] == 401
    assert call("POST", "/api/models/refresh", token=None)[0] == 401
    assert call("DELETE", "/api/models")[0] == 405 and call("GET", "/api/models/check")[0] == 405


# --- the choice on an agent ------------------------------------------------------------------

def test_a_new_agent_is_aws_own(on):
    agent = started()
    assert agent["model"] == CONTRACT["publicAgent"]["awsChooses"]["model"]
    assert agent["does"] == CONTRACT["publicAgent"]["does"]["awsNoFixes"]
    os.environ["CODE_FIXES"] = "true"
    assert call("GET", "/api/board")[1]["agents"][0]["does"] == CONTRACT["publicAgent"]["awsChooses"]["does"]


def test_choosing_only_a_model_stores_it_without_a_deploy(on):
    agent = started()
    before = deploys(on)
    on["crew"].github_service = lambda fresh=False: {"serviceId": "", "state": "none"}  # it needs nothing from GitHub
    status, body = save(agent, model=SONNET, revision=agent["revision"], name=agent["name"], skills=agent["skills"],
                        repos=agent["repos"], orders=agent["orders"], codeReview=agent["codeReview"])
    assert status == 200 and deploys(on) == before
    assert body["status"] == "ready" and body["revision"] == agent["revision"] + 1 and body["busy"] is False
    want = CONTRACT["publicAgent"]["adds"]["model"]
    assert set(body["model"]) == set(want) and body["model"]["id"] == SONNET and body["model"]["investigates"] is False
    assert body["does"] == "Claude Sonnet 5.5 chats. AWS's agent investigates."
    row = on["store"].get("AGENT", agent["id"])
    assert row["modelName"] == "Claude Sonnet 5.5" and row["modelSetBy"] == "operator@example.com" and row["modelSetAt"]
    assert row["applying"] == 0
    # Back to AWS, one press.
    status, body = save(agent, model="", revision=body["revision"])
    assert status == 200 and body["model"]["name"] == "AWS chooses" and deploys(on) == before
    lines = [(x["what"], x["old"], x["new"]) for x in on["store"].list("LOG")]
    assert lines[-2:] == [("the model of Pixel", "AWS chooses", "Claude Sonnet 5.5"), ("the model of Pixel", "Claude Sonnet 5.5", "AWS chooses")]


def test_a_model_and_another_change_deploy_together(on):
    agent = started()
    before = deploys(on)
    status, body = save(agent, model=SONNET, orders="Be short.", revision=agent["revision"])
    assert status == 200 and deploys(on) > before
    assert body["model"]["id"] == SONNET and body["orders"] == "Be short." and body["revision"] == agent["revision"] + 1


def test_newer_text_of_a_playbook_is_still_uploaded(on):
    agent = started()
    row = on["store"].get("AGENT", agent["id"])
    name = sorted(row["applied"]["skills"])[0]
    row["applied"]["skills"][name] = {**row["applied"]["skills"][name], "hash": "old"}
    on["store"].set_fields("AGENT", agent["id"], {"applied": row["applied"]})
    status, body = save(agent, model=SONNET)
    assert status == 200 and body["staleSkills"] == [] and body["model"]["id"] == SONNET


def test_a_save_that_repeats_the_model_deploys_as_before(on):
    agent = started()
    before = deploys(on)
    assert save(agent, model="", repos=agent["repos"])[0] == 200 and deploys(on) > before


def test_an_agent_that_is_not_started_keeps_its_model_through_the_deploy(on):
    agent = recruit()
    status, body = save(agent, model=SONNET, repos=[PROJECT])
    assert status == 200 and body["status"] == "ready" and body["model"]["id"] == SONNET


def refused(case):
    return example("PUT", "/api/agents/0123456789abcdef0123456789abcdef", case)["body"]


@pytest.mark.parametrize("model", ["nobody.knows-it", 7, None, OPUS])
def test_a_model_that_is_not_in_the_list_is_refused(on, model):
    assert save(started(), model=model) == (400, refused("model is not a text, not in the list or hidden"))


@pytest.mark.parametrize("row, case", [
    ({"status": "ready", "checkedAt": 1}, "no good check in the last 7 days"),
    ({"status": "unchecked"}, "no good check in the last 7 days"),
    ({"stoppedAt": 5}, "stopped or not usable"),
    ({"status": "needs-admin"}, "stopped or not usable"),
    ({"status": "no-tools"}, "stopped or not usable"),
])
def test_a_model_without_a_good_check_is_refused(on, row, case):
    agent = started()
    checked(on, SONNET, **row)
    assert save(agent, model=SONNET) == (409, refused(case))
    row = on["store"].get("AGENT", agent["id"])
    assert not row.get("model") and row["applying"] == 0 and row["status"] == "ready"


def test_a_retired_model_is_refused(on):
    relist(on, SONNET, legacy=True)
    assert save(started(), model=SONNET) == (409, refused("legacy"))


def test_an_unknown_price_is_asked_once(on):
    agent = started()
    want = refused("no checked price and no priceUnknownOk")
    assert save(agent, model=NOVA) == (409, want)
    assert save(agent, model=NOVA, priceUnknownOk="yes") == (409, want)
    assert save(agent, model=NOVA, priceUnknownOk=True)[0] == 200


def test_somebody_elses_change_is_not_overwritten(on):
    agent = started()
    assert save(agent, name="Bo", revision=agent["revision"])[0] == 200
    status, body = save(agent, model=SONNET, revision=agent["revision"])
    assert (status, body) == (409, refused("somebody else changed the agent"))


def test_the_model_an_agent_has_is_not_checked_again(on):
    agent = started()
    assert save(agent, model=SONNET)[0] == 200
    checked(on, SONNET, stoppedAt=5)
    assert save(agent, model=SONNET, orders="Be short.")[0] == 200


# --- stopped and retired models on the board -------------------------------------------------

def on_board():
    return call("GET", "/api/board")[1]["agents"][0]


def test_the_board_shows_stopped_retired_and_gone_models(on):
    agent = started()
    save(agent, model=SONNET)
    os.environ["CODE_FIXES"] = "true"
    assert on_board()["does"] == CONTRACT["publicAgent"]["adds"]["does"]
    relist(on, SONNET, legacy=True, legacyAt=1, endsAt=1774828800000)
    assert (on_board()["model"]["legacyAt"], on_board()["model"]["endsAt"]) == (1, 1774828800000)
    checked(on, SONNET, stoppedAt=5)
    got = on_board()
    assert got["model"]["status"] == "stopped" and got["model"]["statusText"] == CONTRACT["codes"]["texts"]["stopped"]["text"]
    assert got["does"] == "Claude Sonnet 5.5 is stopped. AWS's agent investigates and writes fixes."
    os.environ["CODE_FIXES"] = "false"
    assert on_board()["does"] == "Claude Sonnet 5.5 is stopped. AWS's agent investigates."
    on["store"].upsert("SETTING", "models", {"models": []})
    got = on_board()["model"]
    assert (got["status"], got["name"], got["company"], got["figure"]) == ("gone", "Claude Sonnet 5.5", "", "other")
    assert set(got) == set(CONTRACT["publicAgent"]["adds"]["model"])


def test_setup_says_that_models_are_on(on):
    body = call("GET", "/api/setup")[1]
    assert body["models"] == {"state": "ok", "help": CONTRACT["setupStep"]["states"]["ok"]}
    assert "models" not in [s["id"] for s in body["steps"]]


# --- chat ------------------------------------------------------------------------------------

def test_chat_goes_to_the_model_lambda(on):
    agent = started()
    save(agent, model=SONNET)
    path = f"/api/agents/{agent['id']}/messages"
    status, body, _ = call("POST", path, {"text": "Why is the queue so long?"})
    at = int(body["key"].split("-")[0])
    assert status == 202 and on["asked"] == [{"chat": {"agent_id": agent["id"], "text": "Why is the queue so long?", "at": at}}]
    assert "send_message" not in on["devops"].names()
    assert call("GET", path)[1]["busy"] is True
    assert call("POST", path, {"text": "Hello?"})[:2] == (409, {"error": "Pixel is still answering"})


def test_aws_agent_can_answer_one_message(on):
    agent = started()
    save(agent, model=SONNET)
    path = f"/api/agents/{agent['id']}/messages"
    assert call("POST", path, {"text": "Hello", "aws": True})[0] == 202
    assert on["asked"] == [] and "send_message" in on["devops"].names()
    assert on["store"].get("AGENT", agent["id"])["model"] == SONNET
    assert call("POST", path, {"text": "Hello", "aws": False})[0] == 202 and len(on["asked"]) == 1


def test_a_message_that_could_not_be_handed_over_frees_the_agent(on):
    agent = started()
    save(agent, model=SONNET)

    def broken(payload):
        raise RuntimeError("no answer")
    on["invoke_model"] = broken
    assert call("POST", f"/api/agents/{agent['id']}/messages", {"text": "Hello"})[0] == 500
    assert on["store"].get("AGENT", agent["id"])["chatting"] == 0


def test_a_cut_off_answer_of_a_model_offers_the_way_back(on):
    agent = started()
    on["store"].put(f"CHAT#{agent['id']}", f"{now_ms() - 5000:013d}-1", {
        "role": "agent", "text": "", "done": False, "at": 1, "model": SONNET, "modelName": "Claude Sonnet 5.5",
        "doing": "Looking at the metrics", "code": "", "step": ""})
    got = call("GET", f"/api/agents/{agent['id']}/messages")[1]["messages"][0]
    assert (got["role"], got["text"], got["doing"], got["code"], got["done"]) == ("system", app.REPLY_CUT_OFF, "", "no-answer", True)


def test_the_model_lambda_is_asked_in_the_background(on, monkeypatch):
    sent = []

    class Lambda:
        def invoke(self, **request):
            sent.append(request)
    monkeypatch.setattr(app.boto3, "client", lambda name, **kwargs: Lambda())
    monkeypatch.setattr(app, "Store", lambda: None)
    monkeypatch.setattr(app, "_DEPS", {})
    app.deps()["invoke_model"]({"refresh": True})
    assert sent == [{"FunctionName": "acme-pilot-model", "InvocationType": "Event", "Payload": b'{"refresh": true}'}]


def test_model_change_does_not_skip_other_setup_changes(on):
    agent = started()
    stored = on["store"].get("AGENT", agent["id"])
    for key in ("tools", "accounts"):
        assert not model_routes.only_model({"model": SONNET, key: ["another"]}, stored)
    stored["applied"]["ordersHash"] = "old"
    on["store"].set_fields("AGENT", agent["id"], {"applied": stored["applied"]})
    status, body = save(agent, model=SONNET)
    assert status == 200 and body["model"]["id"] == SONNET and not body["staleOrders"]
