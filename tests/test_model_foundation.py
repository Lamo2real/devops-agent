"""What the choice of a model per agent stands on: its settings, and the bootstrap's part of the contract."""

import json
import re
from pathlib import Path

import pytest

import config as c

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = json.loads((ROOT / "tests/fixtures/model_contract.json").read_text())
EXAMPLE = (ROOT / "project.env.example").read_text()
CREW = {"CREW_ENABLED": "true", "CREW_ADMIN_EMAILS": "ops@example.com"}


def load(**overrides):
    return c.load({**c.parse_env_file(EXAMPLE), **{k: str(v) for k, v in overrides.items()}})


def errors_of(**overrides):
    with pytest.raises(c.ConfigError) as exc:
        load(**overrides)
    return exc.value.errors


def error(key):
    return next(s["error"] for s in CONTRACT["settings"] if s["key"] == key)


def test_the_settings_are_those_of_the_contract():
    example = c.parse_env_file(EXAMPLE)
    ours = [v for v in c.SCHEMA if v.key.startswith("MODEL")]
    assert [v.key for v in ours] == [s["key"] for s in CONTRACT["settings"]]
    rendered = {"main": c.render_tfvars(load(), resolve_github=False), "bootstrap": c.render_bootstrap_tfvars(load())}
    for var, setting in zip(ours, CONTRACT["settings"]):
        assert var.default == setting["default"] == example[var.key]
        assert var.kind == {"text": "str"}.get(setting["kind"], setting["kind"])
        for stack, values in rendered.items():
            assert (setting["terraform"] in values) == (stack in setting["stacks"]), (var.key, stack)
            variables = (ROOT / "terraform" / stack / "variables.tf").read_text()
            assert (f'variable "{setting["terraform"]}" {{' in variables) == (stack in setting["stacks"])


def test_the_values_reach_both_stacks():
    off = c.render_tfvars(load(), resolve_github=False)
    assert (off["model_choice_enabled"], off["models_allow_global"], off["model_tokens_per_day"], off["model_review_project_id"]) == (
        False, False, 5000000, "")
    cfg = load(**CREW, MODEL_CHOICE_ENABLED="true", MODELS_ALLOW_GLOBAL="true", MODEL_TOKENS_PER_DAY=1000000, MODEL_REVIEW_PROJECT_ID="proj_a-B_1")
    on = c.render_tfvars(cfg, resolve_github=False)
    assert (on["model_choice_enabled"], on["models_allow_global"], on["model_tokens_per_day"], on["model_review_project_id"]) == (
        True, True, 1000000, "proj_a-B_1")
    assert c.render_bootstrap_tfvars(cfg)["model_choice_enabled"] is True


def test_wrong_settings_are_refused_in_the_words_of_the_contract():
    assert errors_of(MODEL_CHOICE_ENABLED="true") == [error("MODEL_CHOICE_ENABLED")]
    limit = next(s for s in CONTRACT["settings"] if s["key"] == "MODEL_TOKENS_PER_DAY")
    for wrong in (limit["least"] - 1, limit["most"] + 1):
        assert errors_of(MODEL_TOKENS_PER_DAY=wrong) == [limit["error"]]
    for right in (limit["least"], limit["most"]):
        assert load(MODEL_TOKENS_PER_DAY=right)["MODEL_TOKENS_PER_DAY"] == right
    for wrong in ("abc123", "proj_", "proj_a b", "proj_" + "a" * 101):
        assert errors_of(MODEL_REVIEW_PROJECT_ID=wrong) == [error("MODEL_REVIEW_PROJECT_ID")]


def test_the_bootstrap_gives_the_rights_of_the_contract():
    """The Terraform tests check the same names, so a change of the contract is noticed on both sides."""
    wanted = CONTRACT["terraform"]["bootstrap"]
    text = (ROOT / "terraform/bootstrap/main.tf").read_text()
    for statement in wanted["statements"]:
        body = re.search(rf'content \{{\n\s+sid\s+= "{statement["sid"]}"\n(.*?)\n    \}}', text, re.S)[1]
        actions, resources = re.search(r"actions\s+= \[(.*?)\]\s+resources\s+= \[(.*?)\]$", body, re.S).groups()
        assert sorted(re.findall(r'"([^"]+)"', actions)) == sorted(statement["actions"])
        assert re.findall(r'"([^"]+)"', resources) == statement["resources"]


def test_the_administrator_is_told_about_the_bootstrap():
    feature, needs = CONTRACT["terraform"]["bootstrap"]["onboardingRow"].split(" | ")
    guide = (ROOT / "docs/ONBOARDING.md").read_text().replace("`", "")
    assert f"| {feature} | {needs}" in guide
    assert "the AWS administrator runs `make bootstrap` once, before\n# the change is merged" in EXAMPLE.split("MODEL_CHOICE_ENABLED=")[0].rsplit("# ---", 1)[1]
