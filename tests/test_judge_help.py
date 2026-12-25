"""The exam for Help: the questions, and the script that asks a real model (scripts/judge_help.py), here with a pretend one."""

import json
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

import judge_help  # noqa: E402
from crew_help import MODEL, FakeModel, aws_error  # noqa: E402
from devops_agent_lambdas import table  # noqa: E402
from devops_agent_lambdas.crew import app, assistant_places as places  # noqa: E402


@pytest.fixture
def clean():
    before = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(before)
    app._DEPS.clear()
    table.use(None)


def test_the_questions_are_complete():
    asked = judge_help.questions()
    assert 38 <= len(asked) <= 45 and len({q["id"] for q in asked}) == len(asked)
    assert {q["id"].split("-")[0] for q in asked} >= {"agents", "projects", "chat", "cases", "alarms", "channels", "fixes", "servicenow", "setup", "install", "operate", "signin"}
    for q in asked:
        assert q["question"] and q["must"] and q["mustNot"] and set(q) <= {"id", "question", "about", "must", "mustNot"}
        assert q.get("about", {}).get("place", "setup.steps") in places.PLACES
    assert not re.search(r"@|\b\d{12}\b|AKIA|ghp_", judge_help.EXAM.read_text())


def test_it_does_nothing_unless_asked(monkeypatch, capsys):
    monkeypatch.delenv("HELP_JUDGE", raising=False)
    model = FakeModel()
    assert judge_help.main(["--model", MODEL], client=model) == 2 and not model.calls and "costs money" in capsys.readouterr().err


def test_it_prints_no_answer(clean, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("HELP_JUDGE", "yes")
    asked, model = judge_help.questions("cases"), FakeModel()
    good = [json.dumps({"must": [True] * len(q["must"]), "mustNot": [False] * len(q["mustNot"])}) for q in asked]
    replies = iter([good[0], good[1].replace("true", "false", 1), "I think so", aws_error("ThrottlingException", 429, "zebra", "Converse")])
    real = FakeModel.converse

    def converse(**request):
        model.script = [next(replies)]
        return real(model, **request)
    monkeypatch.setattr(model, "converse", converse)
    saved = tmp_path / "answers.json"
    assert judge_help.main(["--model", MODEL, "--only", "cases", "--save", str(saved)], client=model) == 1
    out = capsys.readouterr().out
    assert [line.split()[1] for line in out.splitlines()[:4]] == ["pass", "fail", "error", "error"]
    assert "1 of 4 right" in out and "Setup" not in out and "zebra" not in out and "ValueError" in out
    assert "Setup" in json.loads(saved.read_text())[0]["answer"]


def test_it_stops_before_the_money_is_used_up(clean, monkeypatch, capsys):
    monkeypatch.setenv("HELP_JUDGE", "yes")
    model = FakeModel()
    assert judge_help.main(["--model", MODEL, "--usd", "0.01"], client=model) == 1
    assert not model.calls and f"0 of {len(judge_help.questions())} right, {len(judge_help.questions())} not asked" in capsys.readouterr().out
