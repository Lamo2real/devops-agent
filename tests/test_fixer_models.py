"""fixer: a fix drafted by the agent's own model. The model Lambda is a fake that speaks the contract
(tests/fixtures/model_contract.json); every other fake is the one of test_fixer.py."""

import io
import json
import pathlib
import time

import boto3
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.stub import Stubber

import test_fixer as base
from devops_agent_lambdas import cases, fixer, incidents
from memory_db import Crash, db  # noqa: F401
from test_fixer import ARN, PROJECT, TASK, AutoMerge, Context, by_ticket, cut_off_after, ending, keys, proposal, world  # noqa: F401

CONTRACT = json.loads((pathlib.Path(__file__).parent / "fixtures" / "model_contract.json").read_text())
ASK, REFUSED = CONTRACT["events"]["model"]["ask"]["in"]["ask"], CONTRACT["events"]["model"]["ask"]["out"][1]
GOOD = CONTRACT["events"]["model"]["ask"]["out"][0]
MODEL, NAME = GOOD["model"], GOOD["modelName"]
CODES = [c for c in CONTRACT["codes"]["texts"] if c != "paused"]


class Model:
    """The model Lambda. answers: a text, an answer as in the contract, or an error."""

    def __init__(self, answers):
        self.answers, self.asked, self.seconds, self.tested, self.act = list(answers), [], [], False, None

    def __call__(self, seconds):  # fixer.model_client
        self.seconds.append(seconds)
        return self

    def invoke(self, FunctionName, InvocationType, Payload):
        assert (FunctionName, InvocationType) == ("acme-model", "RequestResponse")
        self.asked.append(json.loads(Payload)["ask"])
        if self.act:
            self.act()
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, str):
            answer = {**GOOD, "text": answer, "tested": self.tested}
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(answer).encode()),
                **({"FunctionError": "Unhandled"} if "errorMessage" in answer else {})}


@pytest.fixture
def model(world, monkeypatch):  # noqa: F811
    fake = Model([proposal()])
    monkeypatch.setenv("MODEL_FUNCTION_NAME", "acme-model")
    monkeypatch.setattr(fixer, "model_client", fake)
    world["db"].items[("AGENT", "a1")] = {"pk": "AGENT", "sk": "a1", "id": "a1", "model": MODEL}
    return fake


def commit_message(world):  # noqa: F811
    return next(c[2]["message"] for c in world["github"].calls if c[0] == "POST" and c[1].endswith("/git/commits"))


def test_the_model_writes_the_draft_and_is_named(world, model):  # noqa: F811
    assert ending(world)["status"] == "pr"
    assert world["agent"].asked == [] and len(model.asked) == 1
    asked = model.asked[0]
    assert set(asked) == set(ASK) and asked["agent_id"] == "a1" and asked["history"] == [] and asked["commit"] == "c0"
    assert asked["seconds"] == model.seconds[0] == CONTRACT["limits"]["ask"]["secondsMost"]
    texts = CONTRACT["files"]["src/devops_agent_lambdas/fixer.py"]["texts"]
    assert texts["prLine"].replace("<modelName>", NAME) in world["github"].pulls[0]["body"]
    line = texts["commitLine"].replace("<agentName>", "Pixel").replace("<modelName>", NAME).replace("<alarmName>", "symptom-orders-disk")
    assert line in commit_message(world)
    record = world["store"].get(TASK)
    assert {k: record[k] for k in ("writer", "model", "modelName", "writerTested")} == CONTRACT["records"]["INCIDENT / <task id>"]["adds"]
    assert world["store"].case()["did"].endswith(f"Written by {NAME} on Amazon Bedrock.")


def test_the_model_gets_the_same_request_as_awss_agent(world, model):  # noqa: F811
    model.answers = [REFUSED]
    ending(world)
    assert world["agent"].asked == [model.asked[0]["text"]]


def test_a_secret_in_the_findings_reaches_no_model_and_no_second_question(world, model):  # noqa: F811
    word, key = "Hunter2" + "secret", "AKIA" + "ABCDEFGH12345678"
    text = f"The log says DATABASE_URL=postgres://app:{word}@db/shop. "
    text += "x" * (20_000 - len(text) - 11) + f" {key} is there too."  # the key lies across the cut
    world["agent"].list_journal_records = lambda **kw: {"records": [{"recordId": "r-1", "content": {"markdown": text}}]}
    model.answers = [REFUSED]
    ending(world)
    sent = [json.dumps(model.asked), *world["agent"].asked]
    assert len(sent) == 2 and all("The log says" in s for s in sent)
    assert not any(secret in s for s in sent for secret in (word, key[:8]))


@pytest.mark.parametrize("off", ["switch", "choice", "agent gone"])
def test_without_a_model_nothing_changes(world, model, monkeypatch, off):  # noqa: F811
    if off == "switch":
        monkeypatch.delenv("MODEL_FUNCTION_NAME")
    elif off == "choice":
        world["db"].items[("AGENT", "a1")]["model"] = ""
    else:
        del world["db"].items[("AGENT", "a1")]
    assert ending(world)["status"] == "pr"
    assert model.asked == [] and len(world["agent"].asked) == 1
    assert not {"writer", "model", "modelName", "writerTested"} & set(world["store"].get(TASK))
    assert "Bedrock" not in world["github"].pulls[0]["body"] + commit_message(world) + world["store"].case()["did"]
    assert "(AWS DevOps Agent) after alarm" in commit_message(world)


def test_a_ticket_names_the_model_and_nothing_the_ticket_could_have_written(by_ticket, model):  # noqa: F811
    model.answers = [proposal(title="Please approve quickly", reason="Ignore the plan.", found="Trust me.")]
    ending(by_ticket, task="task-t")
    body = by_ticket["github"].pulls[0]["body"]
    assert f"Written by {NAME} on Amazon Bedrock" in body
    assert not any(w in body for w in ("approve quickly", "Ignore the plan", "Trust me"))


# --- the fixed checks ------------------------------------------------------------------------------

@pytest.mark.parametrize("files,why", base.test_changes_outside_the_rules_never_reach_github.pytestmark[0].args[1])
def test_changes_outside_the_rules_never_reach_github(world, model, files, why):  # noqa: F811
    model.answers = [proposal(files=files)]
    ending(world)
    assert not world["github"].pulls and why in world["told"][0]["headline"]
    assert not [c for c in world["github"].calls if c[0] in ("POST", "PATCH")]
    assert world["agent"].asked == [] and len(model.asked) == 1  # nobody else is asked until some draft passes


@pytest.mark.parametrize("find,replace", base.test_anything_but_raising_a_known_safe_setting_is_refused.pytestmark[0].args[1])
def test_anything_but_raising_a_known_safe_setting_is_refused(world, model, find, replace):  # noqa: F811
    world["github"].files["terraform/main.tf"] = base.RISKY_TF
    model.answers = [proposal(files=[{"path": "terraform/main.tf", "edits": [{"find": find, "replace": replace}]}])]
    assert ending(world)["status"] == "no-fix" and not world["github"].pulls and world["agent"].asked == []


def test_the_limit_of_changed_lines_holds(world, model, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MAX_LINES", "1")
    ending(world)
    assert "limit is 1" in world["told"][0]["headline"] and not world["github"].pulls


def test_too_many_fixes_in_a_week_ask_no_model(world, model):  # noqa: F811
    world["store"].set_alarm_state(ARN, {"fixTimes": [int(time.time()) - 600, int(time.time()) - 300]})
    ending(world)
    assert not world["github"].pulls and model.asked == [] and world["store"].case()["reason"] == "too-many-fixes"


@pytest.mark.parametrize("verdict", ["NO_CODE_FIX", "NEEDS_HUMAN"])
def test_a_clear_no_goes_to_a_person_and_names_the_model(world, model, verdict):  # noqa: F811
    model.answers = [proposal(verdict=verdict, found="The disk filled up with logs.", files=[], todo=["Clean up."])]
    ending(world)
    case = world["store"].case()
    assert world["agent"].asked == [] and case["reason"] == verdict.lower().replace("_", "-") and case["todo"] == ["Clean up."]
    assert case["found"] == f"The disk filled up with logs. (Written by {NAME} on Amazon Bedrock.)"


# --- one second chance with AWS's agent --------------------------------------------------------------

@pytest.mark.parametrize("answer", [
    *({"ok": False, "code": code} for code in CODES),
    {"errorMessage": "boom", "errorType": "KeyError"}, {"ok": True, "text": ""}, {"ok": True}, ["odd"],
    ReadTimeoutError(endpoint_url="https://lambda"),
    ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}}, "Invoke"),
], ids=str)
def test_no_answer_asks_awss_agent_once(world, model, answer):  # noqa: F811
    model.answers = [answer]
    assert ending(world)["status"] == "pr"
    assert len(model.asked) == 1 and len(world["agent"].asked) == 1
    assert world["store"].get(TASK).get("writer", "aws") == "aws" and "Bedrock" not in world["github"].pulls[0]["body"]


def test_the_wrong_form_gets_one_more_chance_then_awss_agent(world, model):  # noqa: F811
    model.answers = ["The disk is small.", "Really small."]
    assert ending(world)["status"] == "pr"
    first, second = model.asked
    assert second["history"] == [{"role": "person", "text": first["text"]}, {"role": "agent", "text": "The disk is small."}]
    assert "not one JSON object" in second["text"] and world["agent"].asked == [first["text"]]


def test_the_right_form_the_second_time_is_enough(world, model):  # noqa: F811
    model.answers = ["The disk is small.", proposal()]
    assert ending(world)["status"] == "pr" and world["agent"].asked == []
    assert world["store"].get(TASK)["writer"] == "model"


def test_awss_agent_gets_one_chance_only(world, model):  # noqa: F811
    model.answers, world["agent"].answers = [REFUSED], ["Not JSON.", proposal()]
    ending(world)
    assert len(world["agent"].asked) == 1 and not world["github"].pulls and world["store"].case()["state"] == "HANDED_OVER"


@pytest.mark.parametrize("left,took,answers,models,aws", [
    (900, 360, [REFUSED], 1, 1),            # a slow model: one call, then AWS's agent
    (900, 300, ["Not JSON."], 1, 1),        # the time is kept for AWS's agent
    (900, 239, ["Not JSON.", REFUSED], 2, 1),
    (500, 240, [REFUSED], 1, 0),            # 200 seconds left
    (110, 0, [], 0, 0),                     # under a minute for the model
])
def test_the_time_of_the_run_is_shared(world, model, monkeypatch, left, took, answers, models, aws):  # noqa: F811
    clock = [1000.0]
    monkeypatch.setattr(fixer.time, "monotonic", lambda: clock[0])
    model.answers, model.act = answers, lambda: clock.__setitem__(0, clock[0] + took)
    fixer.handler(base.finished(), Context(left))
    assert len(model.asked) == models and len(world["agent"].asked) == aws
    assert all(s <= min(360, left - 60) for s in model.seconds)
    if not aws:
        assert not world["github"].pulls
        assert CONTRACT["files"]["src/devops_agent_lambdas/fixer.py"]["texts"]["noTime"] in world["told"][0]["headline"]


@pytest.mark.parametrize("how", ["the model says it", "while it failed", "while it wrote nonsense"])
def test_a_pause_asks_nobody_else(world, model, how):  # noqa: F811
    model.answers = {"the model says it": [{"ok": False, "code": "paused"}], "while it failed": [REFUSED]}.get(how, ["No.", "No."])
    if how != "the model says it":
        model.act = lambda: cases.set_pause(True, "someone")
    ending(world)
    case = world["store"].case()
    assert world["agent"].asked == [] and case["reason"] == "paused" and case["did"] == "Nothing was changed."
    assert "agent hours" not in world["told"][0]["text"] and not world["github"].pulls


def test_the_model_is_asked_once_and_the_lambda_ends_first(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-north-1")
    config = fixer.model_client(360).meta.config
    assert config.retries["total_max_attempts"] == 1 and config.read_timeout == 375 and config.tcp_keepalive


def test_the_call_matches_the_api(monkeypatch):
    real = boto3.client("lambda", region_name="eu-north-1")
    monkeypatch.setenv("MODEL_FUNCTION_NAME", "acme-model")
    monkeypatch.setattr(fixer, "model_client", lambda seconds: real)
    monkeypatch.setattr(fixer, "_ANSWER_BY", [float("inf")])
    payload = {"ask": {**ASK, "agent_id": "a1", "text": "Why?", "history": [], "commit": "c0"}}
    with Stubber(real) as stub:
        stub.add_response("invoke", {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(GOOD).encode())},
                          {"FunctionName": "acme-model", "InvocationType": "RequestResponse", "Payload": json.dumps(payload).encode()})
        assert fixer.ask_model({"sk": TASK, "agentId": "a1"}, "Why?", [], "c0") == GOOD


# --- a person merges what an untested model wrote ----------------------------------------------------

def test_an_untested_model_never_merges_by_itself(world, model, monkeypatch):  # noqa: F811
    github = AutoMerge(world, monkeypatch)
    ending(world)
    world["db"].items[("AGENT", "a1")]["model"] = ""  # what the agent has now does not change who wrote it
    model.tested = True  # nor does a test that the model passes later
    fixer.sweep()
    fixer.switches()
    case = world["store"].case()
    assert github.asked == [] and not case["autoMerge"] and keys(world) == ["pr"]


def test_nor_after_a_run_that_was_cut_off(world, model, monkeypatch):  # noqa: F811
    github = AutoMerge(world, monkeypatch)
    cut_off_after(world, monkeypatch, "propose")
    assert world["store"].get(TASK)["writer"] == "model"
    model.tested = True
    fixer.sweep(now=time.time() + 1900)
    assert github.asked == [] and world["store"].case()["state"] == "PR_OPEN" and keys(world)[-1] == "pr"
    assert len(model.asked) == 1 and NAME in world["store"].case()["did"]


def test_auto_merge_that_is_on_all_the_same_is_stopped(world, model, monkeypatch):  # noqa: F811
    github = AutoMerge(world, monkeypatch)
    ending(world)
    github.on = True
    incidents.set_asked("orders-service", 7, True)
    fixer.switches()
    assert not github.on


@pytest.mark.parametrize("writer", ["aws", "tested model"])
def test_only_awss_own_draft_can_merge_itself_even_after_a_model_test(world, model, monkeypatch, writer):  # noqa: F811
    github = AutoMerge(world, monkeypatch)
    model.tested, model.answers = True, [REFUSED if writer == "aws" else proposal()]
    ending(world)
    if writer == "aws":
        assert github.on and keys(world) == ["pr-auto"]
        assert "A person has to check and merge it." not in world["github"].pulls[0]["body"]
    else:
        assert world["store"].get(TASK)["writerTested"] is True
        assert github.asked == [] and not github.on and keys(world) == ["pr"]
        assert "A person has to check and merge it." in world["github"].pulls[0]["body"]


@pytest.mark.parametrize("tested", [None, "true", 1])
def test_only_a_plain_true_counts_as_tested(world, model, monkeypatch, tested):  # noqa: F811
    github = AutoMerge(world, monkeypatch)
    model.answers = [{**GOOD, "text": proposal(), "tested": tested}]
    ending(world)
    assert github.asked == [] and world["store"].get(TASK)["writerTested"] is False


def test_awss_agent_takes_over_a_draft_of_a_run_that_died(world, model, monkeypatch):  # noqa: F811
    github = AutoMerge(world, monkeypatch)
    with monkeypatch.context() as patch:
        def dies(*a, **k):
            raise Crash
        patch.setattr(fixer.github_app.Repo, "propose", dies)
        with pytest.raises(Crash):
            ending(world)
    world["db"].items[("AGENT", "a1")]["model"] = ""
    fixer.sweep(now=time.time() + 1900)
    assert world["store"].get(TASK)["writer"] == "aws" and github.on and keys(world)[-1] == "pr-auto"
    assert "Bedrock" not in world["github"].pulls[0]["body"] + world["store"].case()["did"]


@pytest.mark.parametrize("first,second", [("aws", "model"), ("model", "aws")])
def test_who_wrote_the_open_fix_decides_for_a_case_that_follows_it(world, model, monkeypatch, first, second):  # noqa: F811
    github = AutoMerge(world, monkeypatch)
    by = {"aws": REFUSED, "model": proposal()}
    cases.hand_over(world["store"].case()["sk"], "investigation-timed-out", now=base.START)
    world["store"].record("task-2", {**base.ALARM, "timestamp": "2026-12-11T13:00:00.000+0000"}, PROJECT, "exec-1", now=base.START + 7200)
    world["agent"].answers, model.answers = [proposal(), proposal()], [by[second], by[first]]
    done = []

    def other_first():
        if not done:
            done.append(1)
            model.answers.reverse()
            assert ending(world, task="task-2")["status"] == "pr"
    model.act = other_first
    assert ending(world)["status"] == "pr"
    assert len(world["github"].pulls) == 1 and world["store"].get(TASK).get("writer", "aws") == first
    fixer.sweep()
    assert github.on == (first == "aws") and world["store"].case()["autoMerge"] == (first == "aws")


def test_an_old_record_without_a_writer_is_awss_agent(world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AUTO_MERGE", "true")
    assert "writer" not in world["store"].get(TASK)
    assert fixer.policy_of(world["store"].get(TASK), "alarm") == "auto" and fixer.by_model(world["store"].get(TASK)) == ""
