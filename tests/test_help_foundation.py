"""What Help in the crew room (ASSISTANT_*) stands on: its settings, the models' names, the step of the
bootstrap that turns them on, the guides in the package, and the contract the other parts build on."""

import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import boto3
import pytest

import config as c
import help_models
import package_release as pkg
from devops_agent_lambdas.crew import guides

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = json.loads((ROOT / "tests/fixtures/assistant_contract.json").read_text())
SONNET, HAIKU, OPUS = "anthropic.claude-sonnet-5-5", "anthropic.claude-haiku-5-5", "anthropic.claude-opus-5-5"


def env(**overrides):
    values = c.parse_env_file((ROOT / "project.env.example").read_text())
    return {**values, "CREW_ENABLED": "true", "CREW_ADMIN_EMAILS": "ops@example.com", "ASSISTANT_ENABLED": "true",
            **{k: str(v) for k, v in overrides.items()}}


def errors_of(**overrides):
    with pytest.raises(c.ConfigError) as exc:
        c.load(env(**overrides))
    return "\n".join(exc.value.errors)


# --- settings --------------------------------------------------------------------------------

def test_the_settings_are_those_of_the_contract():
    example = c.parse_env_file((ROOT / "project.env.example").read_text())
    ours = [v for v in c.SCHEMA if v.key.startswith("ASSISTANT_")]
    assert [v.key for v in ours] == [s["key"] for s in CONTRACT["settings"]]
    for var, setting in zip(ours, CONTRACT["settings"]):
        assert var.default == setting["default"] == example[var.key]
        assert [x for x in setting.get("choices", []) if x] == list(var.choices)
    off = c.render_tfvars(c.load(example), resolve_github=False)
    assert {k for k in off if k.startswith("assistant_")} == set(CONTRACT["terraform"])
    assert (off["assistant_enabled"], off["assistant_model_id"], off["assistant_clean_model_id"]) == (False, "", "")


def test_help_is_off_by_default_and_the_example_says_what_turning_it_on_means():
    example = (ROOT / "project.env.example").read_text()
    assert not c.load(c.parse_env_file(example))["ASSISTANT_ENABLED"]
    assert "Turning this on accepts Anthropic's terms in AWS and adds cost." in example


@pytest.mark.parametrize("region,model,anywhere,ids", [
    ("eu-north-1", "sonnet", False, [f"eu.{SONNET}", f"eu.{HAIKU}"]),
    ("eu-north-1", "opus", False, [f"eu.{OPUS}", f"eu.{HAIKU}"]),
    ("eu-west-3", "haiku", False, [f"eu.{HAIKU}", f"eu.{HAIKU}"]),
    ("eu-west-2", "sonnet", False, [SONNET, HAIKU]),
    ("eu-north-1", "sonnet", True, [f"eu.{SONNET}", f"eu.{HAIKU}"]),  # allowed, and still not needed
    ("us-east-1", "sonnet", False, [f"us.{SONNET}", f"us.{HAIKU}"]),
    ("ca-central-1", "sonnet", False, [f"ca.{SONNET}", f"ca.{HAIKU}"]),
    ("ca-central-1", "opus", True, [f"global.{OPUS}", f"ca.{HAIKU}"]),
    ("ap-southeast-2", "sonnet", False, [f"au.{SONNET}", f"au.{HAIKU}"]),
    ("ap-northeast-1", "opus", False, [f"jp.{OPUS}", f"jp.{HAIKU}"]),
    ("ap-northeast-2", "opus", True, [OPUS, f"global.{HAIKU}"]),
    ("ap-south-1", "haiku", False, [f"in.{HAIKU}", f"in.{HAIKU}"]),
    ("ap-south-1", "sonnet", True, [f"global.{SONNET}", f"in.{HAIKU}"]),
    ("sa-east-1", "sonnet", True, [f"global.{SONNET}", f"global.{HAIKU}"]),
])
def test_the_model_follows_the_region(region, model, anywhere, ids):
    cfg = c.load(env(AWS_REGION=region, ASSISTANT_MODEL=model, ASSISTANT_GLOBAL=str(anywhere).lower()))
    rendered = c.render_tfvars(cfg, resolve_github=False)
    assert [rendered["assistant_model_id"], rendered["assistant_clean_model_id"]] == ids


@pytest.mark.parametrize("region", c.SUPPORTED_REGIONS)
@pytest.mark.parametrize("model", c.ASSISTANT_MODELS)
def test_every_region_gives_a_model_or_says_what_to_set(region, model):
    try:
        ids = c.load(env(AWS_REGION=region, ASSISTANT_MODEL=model)).assistant_model_ids
        assert all(ids) and not any(i.startswith("global.") for i in ids)
    except c.ConfigError as exc:
        (error,) = exc.errors
        assert "GovCloud" in error if region.startswith("us-gov") else "ASSISTANT_GLOBAL" in error and region in error


def test_wrong_settings_of_help_are_refused():
    assert "needs CREW_ENABLED=true" in errors_of(CREW_ENABLED="false")
    assert "choose another ASSISTANT_MODEL" in errors_of(AWS_REGION="ap-south-1")
    assert "choose another" not in errors_of(AWS_REGION="ap-southeast-1")
    for wrong in (0, 1001):
        assert "between 1 and 1000" in errors_of(ASSISTANT_DAILY_USD=wrong)
    assert "whole number" in errors_of(ASSISTANT_DAILY_USD="2.5")
    for model, least in c.ASSISTANT_DAILY_LEAST.items():  # with less it could not answer one question
        if least > 1:
            assert f"at least {least} with ASSISTANT_MODEL={model}" in errors_of(ASSISTANT_MODEL=model, ASSISTANT_DAILY_USD=least - 1)
        assert c.load(env(ASSISTANT_MODEL=model, ASSISTANT_DAILY_USD=least))["ASSISTANT_DAILY_USD"] == least
    assert "ASSISTANT_VOICE_REGION" in errors_of(ASSISTANT_VOICE_REGION="eu-north-1")
    assert "ASSISTANT_MODEL" in errors_of(ASSISTANT_MODEL="gpt")
    assert c.load(env(ASSISTANT_VOICE_REGION="eu-central-1"))["ASSISTANT_VOICE_REGION"] == "eu-central-1"


def test_voice_regions_have_polly():
    assert set(c.ASSISTANT_VOICE_REGIONS) <= set(boto3.session.Session().get_available_regions("polly"))


# --- turning the models on ---------------------------------------------------------------------

class Aws:
    """Real boto3 clients, so every request is checked against AWS's model, with the answers made here."""

    def __init__(self, **statuses):
        # Per model the subscription's state at each look (the last one stays), and the error of each call.
        self.statuses = {SONNET: ["AVAILABLE"], HAIKU: ["AVAILABLE"], **statuses.pop("statuses", {})}
        self.errors = statuses.pop("errors", {})
        self.calls, self.slept, self.asked = [], 0, []
        self.bedrock, self.runtime = (boto3.client(s, region_name="eu-north-1") for s in ("bedrock", "bedrock-runtime"))
        self.bedrock.meta.events.register("provide-client-params.bedrock.*", self._look)
        self.bedrock.meta.events.register("before-call.bedrock.*", lambda **_: self.answer)
        self.runtime.meta.events.register("provide-client-params.bedrock-runtime.*", self._call)
        self.runtime.meta.events.register("before-call.bedrock-runtime.*", lambda **_: self.answer)

    def _look(self, params, model, **_):
        assert model.name == "GetFoundationModelAvailability"
        left = self.statuses[params["modelId"]]
        status = left.pop(0) if len(left) > 1 else left[0]
        self.answer = NS(status_code=200), {
            "modelId": params["modelId"], "agreementAvailability": {"status": status, "errorMessage": "no payment method"},
            "authorizationStatus": "AUTHORIZED", "entitlementAvailability": "AVAILABLE", "regionAvailability": "AVAILABLE"}

    def _call(self, params, model, **_):
        assert model.name == "Converse"
        self.calls.append(params["modelId"])
        code = self.errors.get(params["modelId"], [""])
        code = code.pop(0) if len(code) > 1 else code[0]
        self.answer = (NS(status_code=403), {"Error": {"Code": code, "Message": "x"}}) if code else (NS(status_code=200), {})

    def sleep(self, seconds):
        self.slept += seconds

    def say(self, answer):
        def reply(question):
            self.asked.append(question)
            return answer
        return reply

    def turn_on(self, answer="y"):
        return help_models.turn_on([f"eu.{SONNET}", f"eu.{HAIKU}"], self.bedrock, self.runtime, self.say(answer),
                                   lambda: self.slept, self.sleep)


@pytest.fixture(autouse=True)
def no_answer_in_the_shell(monkeypatch):
    for name in ("ASSISTANT_ACCEPT_TERMS", "AUTO_APPROVE"):
        monkeypatch.delenv(name, raising=False)


def test_a_call_that_works_before_the_subscription_is_there_proves_nothing(capsys):
    aws = Aws(statuses={SONNET: ["NOT_AVAILABLE", "PENDING", "PENDING", "AVAILABLE"], HAIKU: ["PENDING"]})
    assert aws.turn_on() == 1
    said = capsys.readouterr().err
    assert f"eu.{SONNET}: on" in said and f"eu.{HAIKU}: AWS is still turning it on after 15 minutes" in said
    assert aws.slept == help_models.WAIT_SECONDS and aws.calls == [f"eu.{SONNET}", f"eu.{HAIKU}"]
    assert "accepts Anthropic's terms" in said and len(aws.asked) == 1


def test_no_means_not_now_and_calls_no_model(capsys):
    for answer in ("", "n", "no", "maybe"):
        aws = Aws(statuses={SONNET: ["NOT_AVAILABLE"]})
        assert aws.turn_on(answer) == 0 and aws.calls == []
    assert "To refuse, set ASSISTANT_ENABLED=false" in capsys.readouterr().err


def test_only_its_own_word_in_the_shell_answers_for_the_administrator(monkeypatch):
    monkeypatch.setenv("AUTO_APPROVE", "1")
    aws = Aws(statuses={SONNET: ["NOT_AVAILABLE"]})
    assert aws.turn_on("") == 0 and aws.asked and not aws.calls
    monkeypatch.setenv("ASSISTANT_ACCEPT_TERMS", "yes")
    aws = Aws(statuses={SONNET: ["NOT_AVAILABLE", "AVAILABLE"]})
    assert aws.turn_on("") == 0 and not aws.asked and aws.calls


def test_models_that_are_on_already_are_tried_without_a_question():
    aws = Aws()
    assert aws.turn_on("") == 0
    assert not aws.asked and len(aws.calls) == 2 and not aws.slept


def test_a_refusal_after_activation_names_aws_sales(capsys):
    denied = "AccessDeniedException"
    aws = Aws(statuses={SONNET: ["NOT_AVAILABLE", "PENDING", "AVAILABLE"], HAIKU: ["NOT_AVAILABLE", "PENDING", "AVAILABLE"]},
              errors={f"eu.{SONNET}": [denied], f"eu.{HAIKU}": [denied, ""]})  # refused only while it was set up
    assert aws.turn_on() == 1
    said = capsys.readouterr().err
    assert "AWS Sales" in said.split(f"eu.{SONNET}:")[1].split(f"eu.{HAIKU}:")[0] and f"eu.{HAIKU}: on" in said


def test_missing_rights_and_a_failed_subscription_are_told_without_waiting_long(capsys):
    aws = Aws(statuses={SONNET: ["NOT_AVAILABLE"], HAIKU: ["NOT_AVAILABLE", "ERROR"]},
              errors={f"eu.{SONNET}": ["AccessDeniedException"]})
    assert aws.turn_on() == 1 and aws.slept <= help_models.REFUSED_SECONDS + help_models.ASK_EVERY
    said = capsys.readouterr().err
    assert "did not start the subscription (AccessDeniedException)" in said and "no payment method" in said
    assert said.count("aws-marketplace:Subscribe") == 2


# --- the guides in the package -------------------------------------------------------------------

def test_every_heading_of_the_guides_has_its_own_id():
    parts = guides.parts()  # raises when two are the same
    source = next(r for r in CONTRACT["routes"] if r["path"].endswith("/guide"))["responses"][0]["body"]["parts"][0]
    assert parts[source["id"]]["title"] == source["title"]
    assert guides.part_id("Part 6. Give the setup its permissions (10 minutes)") == "give-the-setup-its-permissions"
    assert "make bootstrap" in parts["give-the-setup-its-permissions"]["markdown"]
    assert "#### Step 4. Test it" in parts["servicenow-tickets-preview"]["markdown"]  # with what is below it
    assert "## Part 13" not in parts["servicenow-tickets-preview"]["markdown"]
    assert guides.version() == "development"


def test_every_table_of_the_guides_has_a_heading_row():
    """A blank line inside a table turns the rest of it into plain text on GitHub."""
    for name in ("START-HERE.md", "ONBOARDING.md"):
        lines, code = (ROOT / "docs" / name).read_text().split("\n"), False
        for n, line in enumerate(lines):
            code ^= line.strip().startswith("```")
            if not code and line.strip().startswith("|") and not lines[n - 1].strip().startswith("|"):
                assert re.fullmatch(r"\s*\|(?:\s*:?-+:?\s*\|)+\s*", lines[n + 1]), f"{name}, line {n + 1}"


def test_the_guides_and_the_app_say_the_bootstrap_comes_before_the_merge():
    start, reference = ((ROOT / "docs" / name).read_text() for name in ("START-HERE.md", "ONBOARDING.md"))
    assert "Everyone, once, before the upgrade is merged" in reference and "Letters such as å, ä, ö and é do not work" in start
    copied = (ROOT / "src/devops_agent_lambdas/crew/web/copy.js").read_text().split("export const helpForAdmin")[1].split("].join")[0]
    assert "don't merge it yet" in copied and copied.index("make bootstrap") < copied.index("Merge the pull request")


def test_the_sign_in_help_has_every_row_and_no_administrator_command():
    text = guides.sign_in_help()
    whole = guides.parts()["sign-in-problems"]["markdown"]
    assert text.count("\n|") == whole.count("\n|") and "**Forgot the password**" in text
    assert not re.search(r"cognito|aws |```|user-pool|below", text)


def test_the_page_gets_the_sign_in_help_without_a_sign_in():
    from devops_agent_lambdas.crew import app

    assert CONTRACT["signInHelp"] == f"/{guides.SIGN_IN_HELP}"
    answer = app.static(CONTRACT["signInHelp"])
    assert answer["headers"]["Content-Type"] == "text/markdown; charset=utf-8"
    import base64
    assert base64.b64decode(answer["body"]).decode() == guides.sign_in_help()


def test_the_build_puts_the_guides_and_the_sign_in_help_in_the_package(tmp_path):
    """The lines of build_lambda.sh, without installing the libraries."""
    script = (ROOT / "scripts/build_lambda.sh").read_text()
    lines = script[script.index('cp -R "$ROOT/src/devops_agent_lambdas"'):script.index("# Smaller, reproducible")]
    subprocess.run(["bash", "-euc", lines], check=True, env={"PATH": "/usr/bin:/bin", "ROOT": str(ROOT), "OUT": str(tmp_path), "PY": sys.executable})
    crew = tmp_path / "devops_agent_lambdas/crew"
    assert (crew / "web/sign-in-help.md").read_text() == guides.sign_in_help()
    for name in guides.FILES:
        assert (crew / "guide" / name).read_bytes() == (ROOT / "docs" / name).read_bytes()
    code = "import guides; print(guides.version(), len(guides.parts()))"
    run = subprocess.run([sys.executable, "-c", code], cwd=crew, capture_output=True, text=True, check=True)
    assert run.stdout.split() == ["development", str(len(guides.parts()))]
    (crew / "guide/VERSION").write_text("v1.3.0\n")
    assert subprocess.run([sys.executable, "-c", code], cwd=crew, capture_output=True, text=True).stdout.startswith("v1.3.0 ")


# --- releases ----------------------------------------------------------------------------------

def test_a_release_tells_which_choices_of_the_model_are_another():
    config_py, example = now = tuple((ROOT / p).read_bytes() for p in pkg.BOOTSTRAP_INPUT_SOURCES)
    assert pkg.help_models(*now) == {"sonnet": f"eu.{SONNET},eu.{HAIKU}", "opus": f"eu.{OPUS},eu.{HAIKU}", "haiku": f"eu.{HAIKU}"}

    def changed(older):
        return pkg.changed_help_models(older, now)
    assert changed(now) == []
    for choice in ("sonnet", "opus"):
        assert changed((config_py.replace(f"claude-{choice}-5-5".encode(), b"claude-x-9"), example)) == [choice]
    assert changed((config_py.replace(b"claude-haiku-5-5", b"claude-x-9"), example)) == ["sonnet", "opus", "haiku"]  # it also cleans dictated text
    assert changed((b"# a release without Help", example)) == []
    # A release that adds a choice, and one that makes another choice the default.
    without = config_py.replace(b'    "opus": "anthropic.claude-opus-5-5",\n', b"")
    assert set(pkg.help_models(without, example)) == {"sonnet", "haiku"} and changed((without, example)) == []
    assert changed((config_py, example.replace(b"ASSISTANT_MODEL=sonnet", b"ASSISTANT_MODEL=opus"))) == ["sonnet"]


def test_the_contract_is_whole():
    paths = [(r["method"], r["path"]) for r in CONTRACT["routes"]]
    assert len(set(paths)) == len(paths)
    codes = {x["body"]["code"] for r in CONTRACT["routes"] for x in r["responses"]
             if isinstance(x["body"], dict) and x["status"] in (409, 429) and "code" in x["body"]}
    assert codes == set(CONTRACT["enums"]["refusal"])
    places = CONTRACT["places"]
    for line in CONTRACT["routes"][0]["responses"][0]["body"]["messages"]:
        assert all(places[p["id"]] == [p["label"], p["hash"]] for p in line["places"])
        assert set(re.findall(r"\[\[go:(.+?)\]\]", line["text"])) == {p["id"] for p in line["places"]}
    assert [v["id"] for v in CONTRACT["voices"]] and set(CONTRACT["browserLanguages"].values()) <= {v["id"] for v in CONTRACT["voices"]}
