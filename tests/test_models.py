"""The list of models, the check of one, and what stops a model.

Every request and every answer goes through botocore's Stubber, so a field that is not in AWS's
model of the call fails the test. The names and sentences come from the contract.
"""

import json
import math
import re
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ParamValidationError, ReadTimeoutError
from botocore.stub import Stubber

import devops_agent_lambdas
from devops_agent_lambdas import models
from memory_db import db  # noqa: F401

CONTRACT = json.loads((Path(__file__).parent / "fixtures" / "model_contract.json").read_text())
NOW = 1766570400000
DAY = 24 * 3600 * 1000
REGION = "eu-north-1"
SONNET = "eu.anthropic.claude-sonnet-5-5"
SONNET_BASE = "anthropic.claude-sonnet-5-5"


def fm(model_id, name, company, on_demand=False, status="ACTIVE", **more):
    return {"modelArn": f"arn:aws:bedrock:{REGION}::foundation-model/{model_id}", "modelId": model_id, "modelName": name,
            "providerName": company, "inputModalities": ["TEXT"], "outputModalities": ["TEXT"],
            "inferenceTypesSupported": ["ON_DEMAND"] if on_demand else [], "modelLifecycle": {"status": status}, **more}


def profile(profile_id, base, *regions):
    return {"inferenceProfileName": "a profile", "inferenceProfileId": profile_id, "status": "ACTIVE", "type": "SYSTEM_DEFINED",
            "inferenceProfileArn": f"arn:aws:bedrock:{REGION}:000000000000:inference-profile/{profile_id}",
            "models": [{"modelArn": f"arn:aws:bedrock:{r}::foundation-model/{base}"} for r in regions]}


FOUNDATION = [
    fm(SONNET_BASE, "Claude Sonnet 5.5", "Anthropic"),
    fm("anthropic.claude-sonnet-5-6", "Claude Sonnet 5.6", "Anthropic"),
    fm("anthropic.claude-mythos-5-2", "Claude Mythos 5.2", "Anthropic", on_demand=True),
    fm("openai.gpt-oss-120b-1:0", "gpt-oss-120b", "OpenAI", on_demand=True),
    fm("openai.gpt-oss-safeguard-120b", "GPT OSS Safeguard 120B", "OpenAI", on_demand=True),
    fm("cohere.embed-v4:0", "Embed v4", "Cohere", on_demand=True),
    fm("amazon.nova-pro-v1:0", "Nova Pro", "Amazon", on_demand=True),
    fm("amazon.nova-canvas-v1:0", "Nova Canvas", "Amazon", on_demand=True, outputModalities=["IMAGE"]),
    fm("anthropic.claude-3-haiku", "Claude 3 Haiku", "Anthropic", on_demand=True, status="LEGACY"),
    fm("meta.llama3-1b", "Llama 3.2 1B Instruct", "Meta", status="LEGACY"),
    fm("mistral.only-provisioned", "Mistral 7B Instruct", "Mistral AI", inferenceTypesSupported=["PROVISIONED"]),
]
PROFILES = [
    profile(SONNET, SONNET_BASE, "eu-north-1", "eu-west-1"),
    profile("global.anthropic.claude-sonnet-5-5", SONNET_BASE, "", "eu-north-1"),
    profile("global.anthropic.claude-sonnet-5-6", "anthropic.claude-sonnet-5-6", "", "eu-north-1"),
    profile("eu.amazon.nova-pro-v1:0", "amazon.nova-pro-v1:0", "eu-north-1", "eu-west-1"),
    profile("eu.meta.llama3-1b", "meta.llama3-1b", "eu-north-1"),
]


def aws_error(code, message="", operation="Converse", status=400):
    return ClientError({"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": status}}, operation)


def by_name(built):
    return {m["name"]: m for m in built["models"] if not m.get("other")}


def reasons(built):
    return {n["name"]: n["why"] for n in built["notHere"]}


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    for name in ("MODELS_ALLOW_GLOBAL", "MODEL_REVIEW_PROJECT_ID", "MODEL_FUNCTION_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(models, "_sleep", lambda seconds: None)


@pytest.fixture
def limits(monkeypatch):
    """model_limits.py, by the names in the contract."""
    calls = []
    fake = types.SimpleNamespace(
        calls=calls, estimate=lambda request: 5000,
        counted=lambda u: math.ceil(u["inputTokens"] + u.get("cacheWriteInputTokens", 0) + u.get("cacheReadInputTokens", 0) / 10 + u["outputTokens"] * 5),
        book=lambda kind, tokens, now=None: calls.append(("book", kind, tokens)) or "2025-12-24",
        settle=lambda kind, day, booked, real: calls.append(("settle", kind, day, booked, real)),
        metric=lambda **values: calls.append(("metric", values)))
    monkeypatch.setitem(sys.modules, "devops_agent_lambdas.model_limits", fake)
    monkeypatch.setattr(devops_agent_lambdas, "model_limits", fake, raising=False)
    return fake


@pytest.fixture
def bedrock():
    client = boto3.client("bedrock", region_name=REGION)
    with Stubber(client) as stub:
        client.stub = stub
        yield client
        stub.assert_no_pending_responses()


@pytest.fixture
def runtime():
    client = boto3.client("bedrock-runtime", region_name=REGION)
    with Stubber(client) as stub:
        client.stub = stub
        yield client
        stub.assert_no_pending_responses()


def ping_request(model_id=SONNET, **more):
    said = CONTRACT["bedrock"]["check"]
    return {"modelId": model_id, "messages": [{"role": "user", "content": [{"text": said["text"]}]}],
            "toolConfig": {"tools": [{"toolSpec": said["tool"]}], "toolChoice": {"auto": {}}},
            "inferenceConfig": {"maxTokens": said["maxTokens"]}, **more}


def answer(*content, stop="end_turn"):
    return {"output": {"message": {"role": "assistant", "content": list(content)}}, "stopReason": stop,
            "usage": {"inputTokens": 100, "outputTokens": 20, "totalTokens": 120}, "metrics": {"latencyMs": 5}}


PONG = answer({"toolUse": {"toolUseId": "t1", "name": "ping", "input": {"word": "ok"}}}, stop="tool_use")


def store_list(db, allow_global=False, at=NOW):  # noqa: F811
    built = models.build(FOUNDATION, PROFILES, REGION, allow_global)
    db.transact([{"put": {"pk": "SETTING", "sk": "models", "refreshedAt": at, "refreshingAt": 0, "problem": "", **built}}])
    return built


def agent(db, name, model=SONNET, at=1):  # noqa: F811
    db.transact([{"put": {"pk": "AGENT", "sk": name.lower(), "id": name.lower(), "name": name, "model": model,
                          "modelName": "Claude Sonnet 5.5", "createdAt": at}}])


def notes(db):  # noqa: F811
    return [j["note"] for j in db.jobs("say")]


def expect_list(bedrock, foundation=FOUNDATION, profiles=PROFILES):
    bedrock.stub.add_response("list_foundation_models", {"modelSummaries": foundation}, {"byOutputModality": "TEXT"})
    asked = {"typeEquals": "SYSTEM_DEFINED", "maxResults": 100}
    bedrock.stub.add_response("list_inference_profiles", {"inferenceProfileSummaries": profiles[:2], "nextToken": "more"}, asked)
    bedrock.stub.add_response("list_inference_profiles", {"inferenceProfileSummaries": profiles[2:]}, {**asked, "nextToken": "more"})


# --- the contract ------------------------------------------------------------------------------

def test_the_sentences_and_the_groups_of_codes_are_those_of_the_contract():
    codes = CONTRACT["codes"]
    assert models.TEXTS == {k: (v["text"], v["step"]) for k, v in codes["texts"].items()}
    assert models.LASTING == set(codes["lasting"])
    assert models.IN_A_ROW == set(codes["inARow"])
    assert models.text_of("") == ("", "")
    assert models.WHY_NOT == CONTRACT["catalogue"]["notHereWhy"]
    assert models.AREAS == CONTRACT["list"]["areas"]
    limits = CONTRACT["limits"]
    assert models.GOOD_FOR_MS == limits["checkGoodForDays"] * DAY
    assert (models.CHECKING_MS, models.REFRESHING_MS) == (limits["checkingSeconds"] * 1000, limits["refreshingSeconds"] * 1000)
    assert models.FAILURES_IN_A_ROW == limits["failuresInARow"]
    assert (models.PING_TRIES, models.PING_SECONDS) == (CONTRACT["bedrock"]["check"]["tries"], limits["check"]["seconds"])


def test_the_catalogue_has_the_shape_of_the_contract_and_claims_nothing():
    have, want = models.catalogue(), CONTRACT["catalogue"]["shape"]
    assert set(want) <= set(have)
    assert (have["hidden"], have["suggested"], have["notHere"]) == (want["hidden"], want["suggested"], want["notHere"])
    assert {k: v["figure"] for k, v in have["companies"].items()} == CONTRACT["characters"]["companies"]
    assert len({m["match"] for m in have["models"]}) == len(have["models"])
    for model in have["models"]:
        assert set(want["models"][0]) <= set(model)
        assert model["match"] == models._plain(model["match"])
        assert not model["investigates"]["ok"] and not model["fixes"]["ok"]
        assert (model["input"] is None) == (model["output"] is None) == (model["priceSource"] == "")
        assert not re.search(r"\b(better|best|smart|smartest)\b|!", model["sentence"])


def test_every_outfit_of_the_contract_is_in_the_catalogue():
    for name, outfit in CONTRACT["characters"]["outfits"].items():
        assert models.entry(name)["outfit"] == outfit, name


def test_the_longest_match_wins_and_only_whole_words_match():
    assert models.entry("Claude Sonnet 5.5")["match"] == "claude sonnet 5.5"
    assert models.entry("Claude Opus 5.7")["match"] == "claude opus"
    assert models.entry("DeepSeek-V3.2")["outfit"] == 2
    assert models.entry("Amazon Nova Pro")["match"] == "nova pro"
    assert models.entry("GPT-6.3 Astral")["match"] == ""
    assert models.entry("Claude Opus 5.6")["review"] and not models.entry("Claude Opus 5.5")["review"]


def test_models_of_every_company_have_a_size():
    """The names as AWS writes them."""
    for name, outfit in {"Qwen3-Coder-30B-A3B-Instruct": 1, "Kimi K2.5": 2, "Kimi K2 Thinking": 2, "gpt-oss-20b": 1, "gpt-oss-120b": 2,
                         "GPT-6 Astra": 4, "GPT-6 Sol": 3, "GPT-5.6 Sol": 3, "GPT-5.6 Terra": 2, "GPT-5.6 Luna": 1, "Pixtral Large": 3,
                         "NVIDIA Nemotron 3 Super 120B": 3, "Nemotron 3 Super 120B": 3, "NVIDIA Nemotron Nano 9B v2": 1,
                         "Nemotron Nano 3 30B": 2, "Grok 4.7": 3, "Grok 4.6": 3, "Gemma 4 31B": 3, "Command R+": 2,
                         "Llama 3.1 405B Instruct": 3, "Mistral Large": 3}.items():
        assert models.entry(name)["outfit"] == outfit, name


def test_every_model_says_how_much_it_can_hold_and_write():
    for known in [*models.catalogue()["models"], models.entry("nobody knows it")]:
        assert 0 < known["maxOutput"] <= known["context"], known["match"]
    assert (models.entry("Qwen3 32B")["context"], models.entry("Mistral Large (24.02)")["maxOutput"]) == (32_000, 4_000)
    none = CONTRACT["catalogue"]["noEntry"]
    assert {k: models.entry("nobody knows it")[k] for k in ("context", "maxOutput")} == {k: none[k] for k in ("context", "maxOutput")}


def test_the_figure_follows_the_beginning_of_the_companys_name():
    assert [models.figure(c) for c in ("Mistral AI", "Z.AI", "AI21 Labs", "Meta", "xAI")] == ["mistral", "zai", "ai21", "metaB", "other"]


def test_the_switch_is_the_name_of_the_function(monkeypatch):
    assert not models.enabled()
    monkeypatch.setenv("MODEL_FUNCTION_NAME", "demo-model")
    assert models.enabled()


# --- the list ----------------------------------------------------------------------------------

def test_the_list_joins_models_and_profiles_by_arn_and_takes_the_nearest_route():
    found = by_name(models.build(FOUNDATION, PROFILES, REGION, True))
    assert found["Claude Sonnet 5.5"] == {
        "id": SONNET, "baseId": SONNET_BASE, "name": "Claude Sonnet 5.5", "company": "Anthropic", "where": "geo",
        "whereText": "Stays in the EU", "legacy": False, "legacyAt": 0, "endsAt": 0, "suggested": False}
    assert (found["Nova Pro"]["id"], found["Nova Pro"]["whereText"]) == ("amazon.nova-pro-v1:0", "Stays in this Region")
    assert (found["Claude Sonnet 5.6"]["where"], found["Claude Sonnet 5.6"]["suggested"]) == ("world", True)
    assert found["Claude Sonnet 5.6"]["whereText"] == "May run anywhere in the world"


def test_worldwide_models_are_left_out_unless_allowed():
    built = models.build(FOUNDATION, PROFILES, REGION, False)
    assert "Claude Sonnet 5.6" not in by_name(built)
    assert reasons(built)["Claude Sonnet 5.6"] == "Only with worldwide processing, which is switched off."
    assert built["models"][0]["name"] == "Claude Sonnet 5.5" and built["models"][0]["suggested"]


def test_embedding_image_and_special_models_are_hidden_everywhere():
    built = models.build(FOUNDATION, PROFILES, REGION, True)
    text = json.dumps(built)
    for word in ("Mythos", "Safeguard", "Embed", "Canvas"):
        assert word not in text
    assert "Mistral 7B Instruct" not in by_name(built)  # it has no route a customer can simply use


def test_legacy_models_stay_in_the_stored_list_with_their_dates_and_give_a_reason():
    ends = datetime(2026, 3, 30, tzinfo=timezone.utc)
    old = fm("anthropic.claude-3-haiku", "Claude 3 Haiku", "Anthropic", on_demand=True,
             modelLifecycle={"status": "LEGACY", "legacyTime": datetime(2025, 9, 30, tzinfo=timezone.utc), "endOfLifeTime": ends})
    built = models.build([old], [], REGION, False)
    line = by_name(built)["Claude 3 Haiku"]
    assert line["legacy"] and line["endsAt"] == int(ends.timestamp() * 1000) and 0 < line["legacyAt"] < line["endsAt"]
    assert reasons(built)["Claude 3 Haiku"] == "AWS is retiring this model."


def test_meta_with_only_legacy_models_gives_one_plain_reason():
    built = models.build(FOUNDATION, PROFILES, REGION, True)
    assert [n for n in built["notHere"] if n["company"] == "Meta"] == [
        {"company": "Meta", "name": "Llama", "why": "AWS is retiring these models and does not let new customers start."}]
    newer = [*FOUNDATION, fm("meta.new", "Llama 9", "Meta", on_demand=True)]
    assert {n["name"] for n in models.build(newer, PROFILES, REGION, True)["notHere"] if n["company"] == "Meta"} == {"Llama 3.2 1B Instruct"}


def test_a_known_model_that_aws_does_not_list_here_says_so():
    why = reasons(models.build(FOUNDATION, PROFILES, REGION, True))
    assert why["Mistral Large 3"] == "Not offered in this Region."
    assert why["Gemini"] == "AWS does not offer it."
    assert "Claude Sonnet 5.5" not in why


@pytest.mark.parametrize("regions, text", [
    (["us-east-1", "us-west-2"], "Stays in the US"),
    (["eu-west-1", "eu-west-2"], "Stays in Europe"),
    (["eu-central-2", "eu-west-1", "us-east-1"], "Stays in Europe and the US"),
    (["ap-south-1", "ca-central-1", "us-east-1"], "Stays in Asia Pacific, Canada and the US"),
])
def test_the_place_comes_from_the_arns_and_not_from_the_name_of_the_profile(regions, text):
    args = [fm("a.b", "B", "A")], [profile("eu.a.b", "a.b", *regions)], REGION
    assert models.build(*args, True)["models"][0]["whereText"] == text
    assert models.build(*args, False)["models"] == []


def test_a_profile_with_one_arn_without_a_region_is_worldwide():
    built = models.build([fm("a.b", "B", "A")], [profile("eu.a.b", "a.b", "eu-west-1", "")], REGION, False)
    assert built["models"] == [] and reasons(built)["B"] == "Only with worldwide processing, which is switched off."


def test_refresh_reads_every_page_and_stores_the_list(db, bedrock):  # noqa: F811
    expect_list(bedrock)
    result = models.refresh(bedrock, NOW)
    have = models.stored()
    assert result == {"models": len(have["models"]), "problem": ""}
    assert (have["refreshedAt"], have["refreshingAt"]) == (NOW, 0)
    assert models.find(SONNET)["baseId"] == SONNET_BASE
    assert models.find("eu.amazon.nova-pro-v1:0")["other"] and models.find("") is None
    assert "other" not in models.find("amazon.nova-pro-v1:0")
    assert not any(m["where"] == "world" for m in db.get("SETTING", "models")["models"])  # not even stored


GLOBAL_SONNET = profile("global.anthropic.claude-sonnet-5-5", SONNET_BASE, REGION, "")


@pytest.mark.parametrize("allow, before, after, model, text", [
    ("true", ([fm(SONNET_BASE, "Claude Sonnet 5.5", "Anthropic")], [GLOBAL_SONNET]),
     ([fm(SONNET_BASE, "Claude Sonnet 5.5", "Anthropic")], [GLOBAL_SONNET, profile(SONNET, SONNET_BASE, "eu-north-1", "eu-west-1")]),
     "global.anthropic.claude-sonnet-5-5", "May run anywhere in the world"),
    ("false", ([fm(SONNET_BASE, "Claude Sonnet 5.5", "Anthropic")], [profile(SONNET, SONNET_BASE, "eu-north-1", "eu-west-1")]),
     ([fm(SONNET_BASE, "Claude Sonnet 5.5", "Anthropic", on_demand=True)], [profile(SONNET, SONNET_BASE, "eu-north-1", "eu-west-1")]),
     SONNET, "Stays in the EU"),
])
def test_a_saved_route_goes_on_when_aws_adds_a_nearer_one(db, bedrock, runtime, limits, monkeypatch, allow, before, after, model, text):  # noqa: F811
    monkeypatch.setenv("MODELS_ALLOW_GLOBAL", allow)
    expect_list(bedrock, *before)
    models.refresh(bedrock, NOW)
    assert "other" not in models.find(model)
    agent(db, "Bo", model)
    expect_list(bedrock, *after)
    runtime.stub.add_response("converse", PONG, ping_request(model))
    assert models.daily(bedrock, runtime, NOW + DAY)["checked"] == 1
    assert models.state(model, NOW + DAY)["status"] == "ready"
    line = models.find(model)
    assert (line["other"], line["whereText"], line["suggested"]) == (True, text, False)
    assert models.public(line, None, NOW, 1)["other"] is True
    [nearest] = [m for m in models.stored()["models"] if not m.get("other")]
    assert nearest["suggested"] and nearest["id"] != model
    # When AWS takes the route away it is gone, as before.
    expect_list(bedrock, [fm(SONNET_BASE, "Claude Sonnet 5.5", "Anthropic", on_demand=True)], [])
    models.refresh(bedrock, NOW + 2 * DAY)
    assert models.check(model, bedrock, runtime, NOW + 2 * DAY)["status"] == "gone"


def test_refresh_allows_worldwide_models_only_with_the_setting(db, bedrock, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MODELS_ALLOW_GLOBAL", "true")
    expect_list(bedrock)
    models.refresh(bedrock, NOW)
    assert models.find("global.anthropic.claude-sonnet-5-6")


@pytest.mark.parametrize("setting, value", [("true", True), ("false", False)])
def test_refresh_stores_the_setting_the_list_was_made_with(db, bedrock, monkeypatch, setting, value):  # noqa: F811
    monkeypatch.setenv("MODELS_ALLOW_GLOBAL", setting)
    expect_list(bedrock)
    models.refresh(bedrock, NOW)
    assert models.stored()["allowGlobal"] is value


@pytest.mark.parametrize("code, message, problem", [
    ("AccessDeniedException", "User: x is not authorized to perform: bedrock:ListFoundationModels", "needs-permissions"),
    ("AccessDeniedException", "no", "needs-permissions"),
    ("ThrottlingException", "slow down", "busy"),
    ("ValidationException", "what", "failed"),
])
def test_when_the_list_fails_the_old_one_stays(db, bedrock, code, message, problem):  # noqa: F811
    store_list(db, at=NOW - DAY)
    models.claim_refresh(NOW)
    bedrock.stub.add_client_error("list_foundation_models", code, message)
    count = len(models.stored()["models"])
    assert models.refresh(bedrock, NOW) == {"models": count, "problem": problem}
    have = models.stored()
    assert (have["refreshedAt"], have["refreshingAt"], have["problem"], len(have["models"])) == (NOW - DAY, 0, problem, count)
    assert problem in CONTRACT["enums"]["problem"]


def test_nothing_stored_yet(db):  # noqa: F811
    assert models.stored() == {"models": [], "notHere": [], "refreshedAt": 0, "refreshingAt": 0, "problem": "", "allowGlobal": None}


def test_only_one_refresh_and_one_check_run_at_a_time(db):  # noqa: F811
    assert models.claim_refresh(NOW) and not models.claim_refresh(NOW + 119_000) and models.claim_refresh(NOW + 120_000)
    assert models.claim_check(SONNET, NOW) and not models.claim_check(SONNET, NOW + 89_000)
    assert models.state(SONNET, NOW + 1000)["status"] == "checking"
    assert models.state(SONNET, NOW + 90_000)["status"] == "unchecked"
    assert models.claim_check(SONNET, NOW + 90_000)


# --- errors ------------------------------------------------------------------------------------

@pytest.mark.parametrize("exc, checking, code", [
    (aws_error("AccessDeniedException", "User: x is not authorized to perform: bedrock:InvokeModel on resource"), False, "needs-permissions"),
    (aws_error("AccessDenied", "User: x is not authorized to perform: sts:AssumeRole on resource"), False, "needs-permissions"),
    (aws_error("ResourceNotFoundException", "Model use case details have not been submitted"), False, "needs-form"),
    (aws_error("ValidationException", "not available under data retention mode 'default'"), False, "needs-review"),
    (aws_error("ThrottlingException"), False, "busy"),
    (aws_error("ModelErrorException"), False, "busy"),
    (aws_error("Odd", status=503), False, "busy"),
    (aws_error("ResourceNotFoundException", "no such model"), False, "gone"),
    (aws_error("ValidationException", "This model doesn't support tool use"), True, "no-tools"),
    (aws_error("ValidationException", "This model doesn't support tool use"), False, "failed"),
    (aws_error("ValidationException", "bad"), True, "failed"),
    (aws_error("ValidationException", "Input is too long for requested model."), False, "used-up"),
    (aws_error("ValidationException", "This model's maximum context length is 32768 tokens"), False, "used-up"),
    (aws_error("ValidationException", "prompt is too long: 201000 tokens > 200000 maximum"), False, "used-up"),
    (aws_error("ValidationException", "Input is too long for requested model."), True, "failed"),  # no question to make smaller
    # Too long an answer was asked for: no question would work, so this must count towards stopping.
    (aws_error("ValidationException", "The maximum tokens you requested exceeds the model limit of 4096"), False, "failed"),
    (aws_error("ValidationException", "max_tokens is too large: 8000"), False, "failed"),
    (EndpointConnectionError(endpoint_url="https://x"), False, "busy"),
    (ReadTimeoutError(endpoint_url="https://x"), False, "busy"),
    (ParamValidationError(report="x"), False, "failed"),
    (KeyError("x"), False, "failed"),
])
def test_each_error_of_aws_has_its_code(exc, checking, code):
    assert models.why(exc, checking=checking) == code


@pytest.mark.parametrize("region, agreement, authorized, entitled, code", [
    ("NOT_AVAILABLE", "PENDING", "AUTHORIZED", "AVAILABLE", "not-here"),
    ("AVAILABLE", "PENDING", "AUTHORIZED", "AVAILABLE", "starting"),
    ("AVAILABLE", "NOT_AVAILABLE", "NOT_AUTHORIZED", "AVAILABLE", "needs-admin"),
    ("AVAILABLE", "ERROR", "AUTHORIZED", "AVAILABLE", "needs-admin"),
    ("AVAILABLE", "AVAILABLE", "NOT_AUTHORIZED", "AVAILABLE", "ask-aws"),
    ("AVAILABLE", "AVAILABLE", "AUTHORIZED", "NOT_AVAILABLE", "ask-aws"),
    ("AVAILABLE", "AVAILABLE", "AUTHORIZED", "AVAILABLE", "ask-aws"),
])
def test_a_plain_refusal_is_explained_by_the_availability(bedrock, region, agreement, authorized, entitled, code):
    bedrock.stub.add_response("get_foundation_model_availability", {
        "modelId": SONNET_BASE, "agreementAvailability": {"status": agreement}, "authorizationStatus": authorized,
        "entitlementAvailability": entitled, "regionAvailability": region}, {"modelId": SONNET_BASE})
    assert models.why(aws_error("AccessDeniedException", "no access"), bedrock, SONNET_BASE) == code


def test_a_refused_availability_means_our_permissions(bedrock):
    bedrock.stub.add_client_error("get_foundation_model_availability", "AccessDeniedException", "no")
    assert models.why(aws_error("AccessDeniedException", "no access"), bedrock, SONNET_BASE) == "needs-permissions"


# --- the check ---------------------------------------------------------------------------------

def test_a_model_that_calls_the_harmless_tool_is_ready(db, bedrock, runtime, limits):  # noqa: F811
    store_list(db)
    models.claim_check(SONNET, NOW)
    runtime.stub.add_response("converse", PONG, ping_request())
    assert models.check(SONNET, bedrock, runtime, NOW) == {"status": "ready", "code": ""}
    assert models.state(SONNET, NOW) == {"status": "ready", "code": "", "checkedAt": NOW}
    assert models.state(SONNET, NOW + 7 * DAY)["status"] == "ready"
    assert models.state(SONNET, NOW + 7 * DAY + 1)["status"] == "unchecked"
    assert limits.calls == [("book", "check", 5000), ("settle", "check", "2025-12-24", 5000, 200), ("metric", {"CountedTokens": 200})]


def test_a_model_that_ignores_the_tool_twice_has_no_tools(db, bedrock, runtime, limits):  # noqa: F811
    store_list(db)
    for _ in range(2):
        runtime.stub.add_response("converse", answer({"text": "pong"}), ping_request())
    assert models.check(SONNET, bedrock, runtime, NOW) == {"status": "no-tools", "code": "no-tools"}


@pytest.mark.parametrize("stop", ["max_tokens", "content_filtered", "malformed_tool_use"])
def test_a_check_that_was_cut_off_says_nothing_about_tools(db, bedrock, runtime, limits, stop):  # noqa: F811
    store_list(db)
    agent(db, "Bo")
    thought = {"reasoningContent": {"reasoningText": {"text": "Hm."}}}
    for _ in range(2):
        runtime.stub.add_response("converse", answer(thought, stop=stop), ping_request())
    assert models.check(SONNET, bedrock, runtime, NOW) == {"status": "busy", "code": "no-answer"}
    runtime.stub.add_response("converse", PONG, ping_request())
    models.check(SONNET, bedrock, runtime, NOW)
    expect_list(bedrock)
    for _ in range(2):
        runtime.stub.add_response("converse", answer(thought, stop=stop), ping_request())
    models.daily(bedrock, runtime, NOW + DAY)
    assert models.state(SONNET, NOW + DAY) == {"status": "ready", "code": "", "checkedAt": NOW}


def test_the_second_try_can_still_be_good(db, bedrock, runtime, limits):  # noqa: F811
    store_list(db)
    runtime.stub.add_client_error("converse", "ThrottlingException", "slow", http_status_code=429)
    runtime.stub.add_response("converse", PONG, ping_request())
    assert models.check(SONNET, bedrock, runtime, NOW)["status"] == "ready"
    assert ("settle", "check", "2025-12-24", 5000, 0) in limits.calls  # a refused call used nothing


@pytest.mark.parametrize("code, message, tries, want", [
    ("ValidationException", "This model doesn't support tool use", 1, ("no-tools", "no-tools")),
    ("ValidationException", "not available under data retention mode 'default'", 1, ("needs-review", "needs-review")),
    ("ResourceNotFoundException", "gone", 1, ("gone", "gone")),
    ("ValidationException", "odd", 1, ("busy", "failed")),
    ("ServiceUnavailableException", "", 2, ("busy", "busy")),
])
def test_a_failed_check_stores_its_status_and_never_stops_the_model(db, bedrock, runtime, limits, code, message, tries, want):  # noqa: F811
    store_list(db)
    for _ in range(tries):
        runtime.stub.add_client_error("converse", code, message)
    assert models.check(SONNET, bedrock, runtime, NOW) == {"status": want[0], "code": want[1]}
    assert models.state(SONNET, NOW) == {"status": want[0], "code": want[1], "checkedAt": NOW}
    assert want[0] in CONTRACT["enums"]["status"]


def test_the_review_project_is_sent_only_for_models_that_need_it(db, bedrock, runtime, limits, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MODEL_REVIEW_PROJECT_ID", "proj_abc123")
    built = models.build([fm("anthropic.claude-fable-5-2", "Claude Fable 5.2", "Anthropic", on_demand=True), *FOUNDATION], PROFILES, REGION, False)
    db.transact([{"put": {"pk": "SETTING", "sk": "models", "refreshedAt": NOW, **built}}])
    runtime.stub.add_response("converse", PONG, ping_request("anthropic.claude-fable-5-2", projectIdentifier="proj_abc123"))
    runtime.stub.add_response("converse", PONG, ping_request())
    assert models.check("anthropic.claude-fable-5-2", bedrock, runtime, NOW)["status"] == "ready"
    assert models.check(SONNET, bedrock, runtime, NOW)["status"] == "ready"


def test_a_model_that_left_the_list_is_gone_without_a_call(db, bedrock, runtime):  # noqa: F811
    assert models.check("eu.old", bedrock, runtime, NOW) == {"status": "busy", "code": "failed"}  # there is no list yet
    store_list(db)
    assert models.check("eu.old", bedrock, runtime, NOW) == {"status": "gone", "code": "gone"}


def test_the_message_of_aws_is_not_logged(db, bedrock, runtime, limits, caplog):  # noqa: F811
    store_list(db)
    runtime.stub.add_client_error("converse", "ValidationException", "the secret question")
    with caplog.at_level("DEBUG", logger="devops_agent_lambdas.models"):
        models.check(SONNET, bedrock, runtime, NOW)
    assert "ValidationException" in caplog.text and "secret question" not in caplog.text


# --- one model on the page ---------------------------------------------------------------------

def test_a_model_on_the_page_looks_like_the_contract():
    line = CONTRACT["records"]["SETTING / models"]["models"][0]
    row = CONTRACT["records"]["MODEL / <model id>"]
    want = next(r for r in CONTRACT["routes"] if r["path"] == "/api/models")["responses"][0]["body"]["models"][0]
    assert models.public(line, row, NOW, 5_000_000) == want


@pytest.mark.parametrize("price, out, level, most", [
    (0.5, 2, "low", 3), (1, 5, "medium", 5), (2, 10, "medium", 10), (4, 20, "high", 20), (2, 30, "medium", 30), (None, None, "unknown", None)])
def test_the_price_and_the_most_a_day_can_cost(monkeypatch, price, out, level, most):
    known = {**models.entry("x"), "input": price, "output": out, "priceSource": "https://aws.amazon.com/bedrock/pricing/" if price else ""}
    monkeypatch.setattr(models, "entry", lambda name: known)
    shown = models.public(CONTRACT["records"]["SETTING / models"]["models"][0], None, NOW, 5_000_000)
    assert (shown["price"], shown["mostPerDay"]) == (level, most)


def test_an_unknown_model_is_shown_plainly():
    line = models.build([fm("x.y", "Y 1", "xAI", on_demand=True)], [], REGION, False)["models"][0]
    shown = models.public(line, None, NOW, 1)
    assert (shown["about"], shown["figure"], shown["outfit"], shown["status"]) == ("A text model from xAI.", "other", 0, "unchecked")


def test_a_stopped_model_shows_why_and_the_check_while_it_runs():
    line = CONTRACT["records"]["SETTING / models"]["models"][0]
    row = {"status": "ready", "checkedAt": NOW, "stoppedAt": NOW, "stoppedCode": "busy"}
    shown = models.public(line, row, NOW, 1)
    assert (shown["status"], shown["statusText"], shown["step"]) == ("stopped", "The model is busy.", "Press Check again, or choose another model.")
    shown = models.public(line, {**row, "stoppedCode": "needs-admin"}, NOW, 1)
    assert shown["step"] == models.TEXTS["needs-admin"][1]
    assert models.public(line, {**row, "checkingAt": NOW}, NOW, 1)["status"] == "checking"


# --- failures and messages ---------------------------------------------------------------------

@pytest.fixture
def told(db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")  # so there is a default target
    return lambda: notes(db)


def test_a_lasting_error_stops_the_model_at_once_and_tells_once(db, told):  # noqa: F811
    store_list(db)
    agent(db, "Bo")
    agent(db, "Ada", at=2)
    assert models.failed(SONNET, "needs-admin", NOW)
    assert models.state(SONNET, NOW) == {"status": "stopped", "code": "needs-admin", "checkedAt": 0}
    assert not models.failed(SONNET, "needs-admin", NOW + 1)
    [note] = told()
    assert note["headline"] == "Claude Sonnet 5.5 is stopped. Your AWS administrator must turn this model on once."
    assert note["todo"] == ["Choose another model for Bo and Ada, or press Check again."]
    assert note["waiting"] == CONTRACT["messages"]["stopped"]["waiting"]
    assert (note["key"], note["kind"]) == ("model-stopped", "update")
    assert db.get("MODEL", SONNET)["toldStopped"] == NOW


def test_three_failures_in_a_row_stop_it_and_a_good_answer_starts_the_count_again(db):  # noqa: F811
    store_list(db)
    assert [models.failed(SONNET, "busy", NOW), models.failed(SONNET, "too-slow", NOW)] == [False, False]
    models.succeeded(SONNET)
    for code in ("refused", "used-up", "day-limit", "paused"):  # not a fault of the model's service
        assert not models.failed(SONNET, code, NOW)
    assert db.get("MODEL", SONNET)["failedInARow"] == 0
    assert [models.failed(SONNET, c, NOW) for c in ("busy", "failed", "no-answer")] == [False, False, True]


def test_two_failures_at_the_same_moment_are_both_counted(db):  # noqa: F811
    db.before_write.append(lambda: models.failed(SONNET, "busy", NOW))
    models.failed(SONNET, "busy", NOW)
    assert db.get("MODEL", SONNET)["failedInARow"] == 2


def test_nobody_is_told_about_a_model_that_no_agent_uses(db, told):  # noqa: F811
    store_list(db)
    assert models.failed(SONNET, "gone", NOW)
    assert told() == []


def test_a_good_check_ends_stopped_and_a_bad_one_does_not(db, bedrock, runtime, limits):  # noqa: F811
    store_list(db)
    models.failed(SONNET, "needs-admin", NOW)
    runtime.stub.add_client_error("converse", "ResourceNotFoundException", "x")
    models.check(SONNET, bedrock, runtime, NOW)
    assert models.state(SONNET, NOW)["status"] == "stopped" and models.state(SONNET, NOW)["code"] == "gone"
    runtime.stub.add_response("converse", PONG, ping_request())
    models.check(SONNET, bedrock, runtime, NOW)
    assert models.state(SONNET, NOW)["status"] == "ready"


# --- every day ---------------------------------------------------------------------------------

def test_the_daily_check_tells_once_that_a_model_is_being_retired(db, bedrock, runtime, limits, told):  # noqa: F811
    old = fm(SONNET_BASE, "Claude Sonnet 5.5", "Anthropic", modelLifecycle={
        "status": "LEGACY", "endOfLifeTime": datetime(2026, 3, 30, tzinfo=timezone.utc)})
    agent(db, "Bo")
    agent(db, "Max", model="")
    for day in range(2):
        expect_list(bedrock, [old, *FOUNDATION[1:]])
        runtime.stub.add_response("converse", PONG, ping_request())
        result = models.daily(bedrock, runtime, NOW + day * DAY)
        assert (result["checked"], result["told"]) == (1, 1 - day)
    [note] = told()
    assert note["headline"] == "Claude Sonnet 5.5 stops on 30 March. Choose another model for Bo."
    assert (note["key"], note["todo"]) == ("model-legacy", [])


def test_a_retired_model_without_a_date(db, told):  # noqa: F811
    agent(db, "Bo")
    models._tell_legacy({"id": SONNET, "name": "Claude Sonnet 5.5", "endsAt": 0}, models._users()[SONNET], NOW)
    assert told()[0]["headline"] == "AWS is retiring Claude Sonnet 5.5. Choose another model for Bo."


def test_the_daily_check_also_tries_stopped_models_nobody_uses(db, bedrock, runtime, limits):  # noqa: F811
    store_list(db)
    models.failed(SONNET, "needs-admin", NOW)
    expect_list(bedrock)
    runtime.stub.add_response("converse", PONG, ping_request())
    assert models.daily(bedrock, runtime, NOW)["checked"] == 1
    assert models.state(SONNET, NOW)["status"] == "ready"


def test_the_daily_check_sends_a_stop_message_that_was_not_stored(db, bedrock, runtime, limits, told, monkeypatch):  # noqa: F811
    store_list(db)
    agent(db, "Bo")
    with monkeypatch.context() as m:
        m.setattr(models.cases, "tell", lambda *a, **k: (_ for _ in ()).throw(aws_error("ThrottlingException")))
        assert models.failed(SONNET, "needs-admin", NOW)
    assert told() == []
    expect_list(bedrock)
    runtime.stub.add_client_error("converse", "ResourceNotFoundException", "x")
    assert models.daily(bedrock, runtime, NOW + DAY)["told"] == 1
    assert len(told()) == 1


def test_a_busy_moment_in_the_daily_check_keeps_a_good_check(db, bedrock, runtime, limits):  # noqa: F811
    store_list(db)
    agent(db, "Bo")
    runtime.stub.add_response("converse", PONG, ping_request())
    models.check(SONNET, bedrock, runtime, NOW)
    expect_list(bedrock)
    for _ in range(2):
        runtime.stub.add_client_error("converse", "ThrottlingException", "x")
    models.daily(bedrock, runtime, NOW + DAY)
    assert models.state(SONNET, NOW + DAY) == {"status": "ready", "code": "", "checkedAt": NOW}


def test_the_daily_check_goes_on_with_the_old_list_when_aws_does_not_answer(db, bedrock, runtime, limits):  # noqa: F811
    store_list(db)
    agent(db, "Bo")
    bedrock.stub.add_client_error("list_foundation_models", "ThrottlingException", "x")
    runtime.stub.add_response("converse", PONG, ping_request())
    result = models.daily(bedrock, runtime, NOW + DAY)
    assert result["checked"] == 1 and result["models"] > 0 and models.stored()["problem"] == "busy"


def test_check_timeout_keeps_the_booking(db, bedrock, runtime, limits):  # noqa: F811
    store_list(db)
    for _ in range(models.PING_TRIES):
        runtime.stub.add_client_error("converse", "ModelTimeoutException")
    assert models.check(SONNET, bedrock, runtime, NOW)["code"] == "busy"
    assert limits.calls == [("book", "check", 5000)] * models.PING_TRIES


def test_tightening_the_switch_also_blocks_cached_routes(db, monkeypatch):  # noqa: F811
    built = models.build(FOUNDATION, [profile(SONNET, SONNET_BASE, REGION, "eu-west-2")], "us-east-1", True)
    db.transact([{"put": {"pk": "SETTING", "sk": "models", **built}}])
    monkeypatch.setenv("MODELS_ALLOW_GLOBAL", "true")
    assert models.find(SONNET) and models.find("amazon.nova-pro-v1:0")
    monkeypatch.setenv("MODELS_ALLOW_GLOBAL", "false")
    assert models.find(SONNET) is None and not models.stored()["models"]


def test_a_known_eu_route_wins_over_a_shorter_route_outside():
    near = profile("other", SONNET_BASE, "eu-west-2")
    built = models.build(FOUNDATION, [near, *PROFILES], REGION, False)
    assert by_name(built)["Claude Sonnet 5.5"]["id"] == SONNET
