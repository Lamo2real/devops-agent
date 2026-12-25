"""The pretend Bedrock of crew-dev (scripts/crew_models.py): what it answers is what AWS could answer."""

import json
import os
from importlib.util import find_spec
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

import crew_dev
import crew_models
from crew_models import FakeBedrock, FakeReaderAws, FakeRuntime, error, fake_code, say, use
from test_crew import call, d  # noqa: F401 - d is the fixture

CONTRACT = json.loads((Path(__file__).parent / "fixtures" / "model_contract.json").read_text())
CODES = set(CONTRACT["codes"]["texts"])
MODULES = ("models", "model_limits", "model_tools", "model_loop", "model_lambda", "crew.model_routes")
whole = pytest.mark.skipif(any(find_spec(f"devops_agent_lambdas.{m}") is None for m in MODULES), reason="needs every part of the model choice")
SONNET, MISTRAL = "eu.anthropic.claude-sonnet-5-5", "mistral.magistral-small-2509"
SPEC = {"toolSpec": {"name": "metrics", "inputSchema": {"json": {"type": "object"}}}}


def asks(model=SONNET, *messages, **more):
    return {"modelId": model, "messages": list(messages) or [{"role": "user", "content": [{"text": "Why is the queue so long?"}]}],
            "inferenceConfig": {"maxTokens": 100}, **more}


# --- the lists -----------------------------------------------------------------------------------

def test_the_lists_are_answers_aws_could_give_and_need_every_page():
    bedrock, found, page = FakeBedrock(), [], {}
    models = {m["modelId"]: m for m in bedrock.list_foundation_models(**CONTRACT["bedrock"]["list"][0]["request"])["modelSummaries"]}
    while True:
        answer = bedrock.list_inference_profiles(**CONTRACT["bedrock"]["list"][1]["request"], **page)
        found += answer["inferenceProfileSummaries"]
        if "nextToken" not in answer:
            break
        page = {"nextToken": answer["nextToken"]}
    assert page and len({p["inferenceProfileId"] for p in found}) == len(found)
    assert "cohere.embed-v4:0" not in models and models["example.classic-v1:0"]["modelLifecycle"]["status"] == "LEGACY"
    for profile in found:
        assert {m["modelArn"].split("foundation-model/")[1] for m in profile["models"]} <= set(models)
    everywhere = next(p for p in found if p["inferenceProfileId"].startswith("global."))
    assert any(m["modelArn"].startswith("arn:aws:bedrock:::") for m in everywhere["models"])


def test_an_error_of_a_list_is_raised_and_a_wrong_request_is_refused():
    bedrock = FakeBedrock()
    with pytest.raises(AssertionError):
        bedrock.list_foundation_models(byOutput="TEXT")
    bedrock.errors["ListFoundationModels"] = error("AccessDeniedException", operation="ListFoundationModels")
    with pytest.raises(ClientError):
        bedrock.list_foundation_models()


def test_there_is_an_example_of_every_status():
    habits = set(crew_models.HABITS.values())
    # "starting" and "failed" are shown as busy with their own code.
    assert habits - {"starting", "failed"} == set(CONTRACT["enums"]["status"])
    assert habits - {"ready", "unchecked", "checking"} <= CODES


# --- converse ------------------------------------------------------------------------------------

def test_a_script_is_played_in_order_and_then_the_model_answers_by_itself():
    runtime = FakeRuntime()
    runtime.script = [use("metrics", {"namespace": "AWS/SQS"}), error("ThrottlingException"), say("Done.")]
    assert runtime.converse(**asks())["stopReason"] == "tool_use"
    with pytest.raises(ClientError):
        runtime.converse(**asks())
    assert runtime.converse(**asks())["output"]["message"]["content"] == [{"text": "Done."}]
    assert runtime.converse(**asks())["stopReason"] == "end_turn" and len(runtime.calls) == 4


def test_the_harmless_tool_of_the_check_is_called():
    ping = CONTRACT["bedrock"]["check"]["tool"]
    spec = {"toolSpec": {"name": ping["name"], "description": ping["description"], "inputSchema": ping["inputSchema"]}}
    answer = FakeRuntime().converse(**asks(toolConfig={"tools": [spec], "toolChoice": {"auto": {}}}))
    assert any(b.get("toolUse", {}).get("name") == "ping" for b in answer["output"]["message"]["content"])


ASKED = {"role": "user", "content": [{"text": "Why?"}]}
USED = use("metrics", {})["output"]["message"]
RESULT = {"role": "user", "content": [{"toolResult": {"toolUseId": USED["content"][1]["toolUse"]["toolUseId"], "content": [{"text": "5"}]}}]}


@pytest.mark.parametrize("wrong", [
    asks(SONNET, ASKED, ASKED),
    asks(SONNET, ASKED, USED, ASKED, toolConfig={"tools": [SPEC]}),
    asks(SONNET, ASKED, USED, RESULT),
    asks(SONNET, {"role": "user", "content": [{"text": " "}]}),
    asks(inferenceConfig={"maxTokens": 100, "temperature": 0.5}),
    asks(tools=[]),
], ids=["two questions", "no result", "tools without toolConfig", "empty text", "temperature", "unknown field"])
def test_what_aws_would_refuse_is_refused(wrong):
    with pytest.raises(AssertionError):
        FakeRuntime().converse(**wrong)


def test_a_tool_result_is_accepted():
    assert FakeRuntime().converse(**asks(SONNET, ASKED, USED, RESULT, toolConfig={"tools": [SPEC]}))["stopReason"] == "end_turn"


# --- what the tools read ---------------------------------------------------------------------------

def test_the_reader_answers_in_the_shapes_of_aws():
    aws = FakeReaderAws()
    assert aws("cloudwatch").describe_alarms(StateValue="ALARM")["MetricAlarms"]
    started = aws("logs").start_query(logGroupNames=["/aws/lambda/worker"], startTime=1, endTime=2, queryString="fields @message")
    assert aws("logs").get_query_results(**started)["statistics"]["bytesScanned"] == 250_000.0
    assert aws("cloudtrail").lookup_events()["Events"][0]["EventName"].startswith("Update")
    assert aws("lambda").get_function_configuration(FunctionName="worker")["Environment"]
    assert [c[1] for c in aws.calls][:2] == ["DescribeAlarms", "StartQuery"]
    with pytest.raises(AssertionError):
        aws("sqs").get_queue_url(Name="orders")
    with pytest.raises(AttributeError):
        aws("cloudwatch").no_such_call()


def test_every_call_the_reader_role_may_make_has_an_answer():
    """The resource tool's calls exist in botocore under these names."""
    services = {"elasticloadbalancing": "elbv2", "tag": "resourcegroupstaggingapi"}
    for actions in CONTRACT["tools"]["resourceKinds"].values():
        for action in actions:
            service, name = action.split(":")
            assert name in crew_models._model(services.get(service, service)).operation_names


def test_the_code_reader_answers_as_in_the_contract():
    agent, reader = "a" * 32, CONTRACT["events"]["codeReader"]
    listed = fake_code({"list": {"agent_id": agent, "commit": "", "under": "terraform/"}})
    read = fake_code({"read": {"agent_id": agent, "commit": "", "path": "terraform/storage.tf"}})
    assert set(listed) == set(reader["list"]["out"]) and set(read) == set(reader["read"]["out"])
    for path, code in ((".env", "not-allowed"), ("../x", "not-allowed"), ("gone.tf", "not-found")):
        assert fake_code({"read": {"agent_id": agent, "commit": "", "path": path}}) == {"ok": False, "code": code}
        assert code in reader["codes"]


# --- crew-dev, with every part -----------------------------------------------------------------------

def test_without_the_switch_crew_dev_knows_nothing_of_models(d):  # noqa: F811
    desk = type("Desk", (), {"deps": d, "messages": []})()
    assert crew_dev.dev_route(desk, "POST", "/api/dev/models", "{}")[0] == 404 and "MODEL_FUNCTION_NAME" not in os.environ


@pytest.fixture
def on(d, monkeypatch):  # noqa: F811
    import crew_samples
    from devops_agent_lambdas import model_lambda, model_loop, model_tools

    monkeypatch.setattr(model_lambda, "_CLIENTS", {})
    monkeypatch.setattr(model_tools, "reader", model_tools.reader)
    monkeypatch.setattr(model_loop, "run", model_loop.run)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    crew_samples.fill(d)
    crew_models.outcomes(crew_models.turn_on(d))
    monkeypatch.setitem(d, "invoke_model", lambda payload: model_lambda.handler(payload))
    crew_models.seed(d)
    return d


@whole
def test_the_page_shows_one_model_in_every_status(on):
    answer = call("GET", "/api/models")[1]
    shown = {m["name"]: m for m in answer["models"]}
    assert {m["status"] for m in shown.values()} == set(CONTRACT["enums"]["status"])
    assert (shown["GLM 4.7"]["status"], shown["GLM 4.7"]["code"]) == ("busy", "starting")
    assert "Example Classic" in shown and "Claude Sonnet 5.6" not in shown  # an agent uses the first; the second runs worldwide
    assert {"Meta", "Google"} <= {m["company"] for m in answer["notHere"]}
    agents = {a["name"]: a["model"] for a in call("GET", "/api/board")[1]["agents"]}
    assert (agents["Pixel"]["name"], agents["Penny"]["name"], agents["Atlas"]["name"]) == ("Claude Sonnet 5.5", "Example Classic", "AWS chooses")


@whole
def test_a_real_check_ends_in_the_status_that_was_shown(on):
    from devops_agent_lambdas import models
    for line in models.stored()["models"]:
        habit = crew_models.HABITS[line["baseId"]]
        if habit in ("unchecked", "checking", "stopped"):
            continue
        before = models.state(line["id"], on["now_ms"]())
        found = models.check(line["id"], on["models_fakes"].bedrock, on["models_fakes"].runtime, on["now_ms"]())
        assert found == {"status": before["status"], "code": before["code"]}, line["name"]


@whole
@pytest.mark.parametrize("ends", sorted(CODES))
def test_crew_dev_can_show_every_message(on, ends):
    desk = type("Desk", (), {"deps": on, "messages": []})()
    assert crew_dev.dev_route(desk, "POST", "/api/dev/models", json.dumps({"ends": ends}))[0] == 200
    if ends == "off":
        assert call("GET", "/api/models")[1]["enabled"] is False
    else:
        chat = f"/api/agents/{1:032x}/messages"
        assert call("POST", chat, {"text": "Why is the queue so long?"})[0] == 202
        last = call("GET", chat)[1]["messages"][-1]
        assert last["code"] == ends and last["text"] == CONTRACT["codes"]["texts"][ends]["text"] and last["done"]
    assert crew_dev.dev_route(desk, "POST", "/api/dev/models", '{"ends": ""}')[0] == 200
    assert call("GET", "/api/models")[1]["tokens"]["used"] == 0
    assert call("GET", "/api/board")[1]["agents"][0]["model"]["status"] == "ready"


@whole
def test_an_unknown_ending_is_refused(on):
    desk = type("Desk", (), {"deps": on, "messages": []})()
    assert crew_dev.dev_route(desk, "POST", "/api/dev/models", '{"ends": "sideways"}')[0] == 400


@whole
def test_a_fix_of_a_named_model_never_goes_live_by_itself_in_crew_dev(on, monkeypatch):
    import crew_samples
    asked = []
    monkeypatch.setattr(crew_samples, "fix_ready", lambda *a, auto=False, **k: asked.append(auto))
    for agent, by_itself in ((f"{1:032x}", False), (f"{3:032x}", True)):
        crew_samples.life("c", 1, "r", "fixed", by_person=crew_samples.writes_with_a_model(agent))[0](0)
        assert asked.pop() is by_itself
