"""One agent gets a model of its own, from the choice to the merged fix, through the real handlers.

The crew room, the model Lambda, the desk and the fixer share one table in memory. Only Bedrock, AWS's own
agent, GitHub and the clock are pretended (scripts/crew_models.py and test_journeys.py)."""

import json
import os
from importlib.util import find_spec

import pytest

import crew_dev
import crew_models
from crew_models import error, say, use
from devops_agent_lambdas import cases, fixer
from devops_agent_lambdas.crew import app
from memory_db import db  # noqa: F401
from test_crew import call
from test_fixer import proposal
from test_journeys import DEFAULT, MINUTE, REPO, world  # noqa: F401

MODULES = ("models", "model_limits", "model_tools", "model_loop", "model_lambda", "crew.model_routes")
pytestmark = pytest.mark.skipif(any(find_spec(f"devops_agent_lambdas.{m}") is None for m in MODULES) or not hasattr(fixer, "ask_model"),
                                reason="needs every part of the model choice")
SONNET, NAME, PIXEL = "eu.anthropic.claude-sonnet-5-5", "Claude Sonnet 5.5", "a" * 32
LOOK = ("code_read", {"path": "terraform/storage.tf"})


@pytest.fixture
def room(world, db, monkeypatch):  # noqa: F811
    """The crew room on the table of the other Lambdas, with the switch on."""
    from devops_agent_lambdas import model_lambda, model_tools
    from devops_agent_lambdas.crew.agents import Crew

    before = dict(os.environ)
    deps = crew_dev.wire()
    os.environ.update({**before, "CODE_FIXES": "true", "CODE_FIX_AUTO_MERGE": "true", "AUTO_MERGE": "true",
                       **{k: crew_dev.DEV_ENV[k] for k in ("TABLE_NAME", "USER_POOL_ID", "USER_POOL_CLIENT_ID", "MAIN_AGENT_SPACE_ID",
                                                           "AGENTSPACE_ROLE_ARN", "OPERATOR_ROLE_ARN", "GITHUB_SERVICE_ID", "GITHUB_MODE")}})
    cases.use(db)
    deps["store"] = crew_dev.FakeStore(db)
    deps["crew"] = Crew(deps["devops"], deps["store"], os.environ, secrets=deps["secrets"])
    monkeypatch.setattr(model_lambda, "_CLIENTS", {})
    monkeypatch.setattr(model_tools, "reader", model_tools.reader)
    world.fakes = crew_models.turn_on(deps)
    deps["invoke_model"] = lambda payload: model_lambda.handler(payload)  # at once, not in a thread
    monkeypatch.setattr(fixer, "model_client", lambda seconds: world.fakes.lam)
    world.by_itself = []  # the fixes GitHub was told to merge by itself
    monkeypatch.setattr(fixer, "start_auto_merge", lambda repo, incident, pull: world.by_itself.append(incident["sk"]) or True)
    agent = {**db.items.pop(("AGENT", "a1")), "sk": PIXEL, "id": PIXEL, "status": "ready", "skills": [], "orders": "", "codeReview": True,
             "revision": 1, "createdAt": 1, "chatting": 0, "applying": 0}
    db.items[("AGENT", PIXEL)] = agent
    db.items[("REPO", REPO)].update(agent=PIXEL, policy="auto")
    yield world
    app._DEPS.clear()
    os.environ.clear()
    os.environ.update(before)


def choose(model=SONNET):
    """What a person does on the page: look for models, check one, and save it."""
    assert call("POST", "/api/models/refresh", {})[0] == 202
    refused = call("PUT", f"/api/agents/{PIXEL}", {"model": model, "priceUnknownOk": True, "revision": 1})
    assert (refused[0], refused[1]["code"]) == (409, "unchecked")
    assert call("POST", "/api/models/check", {"id": model})[0] == 202
    status, agent, _ = call("PUT", f"/api/agents/{PIXEL}", {"model": model, "priceUnknownOk": True, "revision": 1})
    assert status == 200 and agent["model"]["name"] == NAME
    return agent


def ask(world, text, **more):  # noqa: F811
    world.now += MINUTE
    assert call("POST", f"/api/agents/{PIXEL}/messages", {"text": text, **more})[0] == 202
    answer = call("GET", f"/api/agents/{PIXEL}/messages")[1]
    assert not answer["busy"]
    return answer["messages"][-1]


def until_the_fix(world, name="symptom-orders-disk"):  # noqa: F811
    world.fire(name)
    world.minutes(2)
    world.now += 10 * MINUTE
    done = world.ends(len(world.tasks))
    world.minutes()
    return done


def test_a_chosen_model_chats_and_writes_a_fix_that_a_person_merges(room):
    agent = choose()
    assert agent["does"] == f"{NAME} chats and writes fixes. A person merges them. AWS's agent investigates."
    room.fakes.runtime.script = [use("metrics", {"namespace": "AWS/SQS", "metric": "ApproximateAgeOfOldestMessage"}), say("The queue is 14 minutes behind.")]
    line = ask(room, "Why is the queue so long?")
    assert (line["text"], line["modelName"], line["done"]) == ("The queue is 14 minutes behind.", NAME, True)
    assert "GetMetricData" in [name for _, name, _ in room.fakes.aws.calls]

    room.fakes.runtime.script = [use(*LOOK), say(proposal())]
    assert until_the_fix(room)["status"] == "pr"
    assert len(room.tasks) == 1 and room.tasks[0]["agentSpaceId"] == "space-pixel"  # AWS's agent investigated
    case = room.case()
    assert cases.shown(case) == "Waiting for you" and not case.get("autoMerge") and not room.by_itself  # the project says auto, the model is not tested
    made = next(body for method, url, body in room.github.calls if method == "POST" and url.endswith("/pulls"))
    assert f"Written by {NAME} on Amazon Bedrock. A person has to check and merge it." in made["body"]
    room.merge()
    room.now += 5 * MINUTE
    room.sweep()
    assert room.ok()["status"] == "fixed"
    room.minutes(3)
    assert cases.shown(room.case()) == "Fixed" and len(room.github.pulls) == 1 and not room.db.jobs()


def test_a_model_that_stops_halfway_leaves_the_fix_to_awss_agent(room):
    choose()
    denied = error("AccessDeniedException", "User: x is not authorized to perform: bedrock:InvokeModel")
    room.fakes.runtime.script = [use(*LOOK), denied]
    room.answers = [proposal()]
    assert until_the_fix(room)["status"] == "pr"
    (incident,) = room.db.all("INCIDENT")
    assert incident.get("writer", "aws") == "aws"
    made = next(body for method, url, body in room.github.calls if method == "POST" and url.endswith("/pulls"))
    assert "Amazon Bedrock" not in made["body"] and room.by_itself == ["task-1"]  # AWS's agent wrote it: the project's own choice counts
    told = room.read(f"{NAME} is stopped.", DEFAULT)
    assert len(told) == 1 and "Choose another model for Pixel" in told[0]

    calls = len(room.fakes.runtime.calls)
    line = ask(room, "Are you there?")
    assert (line["role"], line["code"], len(room.fakes.runtime.calls)) == ("system", "stopped", calls)  # no call to a stopped model
    agent = next(a for a in call("GET", "/api/board")[1]["agents"] if a["id"] == PIXEL)
    assert agent["model"]["status"] == "stopped" and agent["does"] == f"{NAME} is stopped. AWS's agent investigates and writes fixes."

    assert call("POST", "/api/models/check", {"id": SONNET})[0] == 202  # the administrator repaired it
    room.fakes.runtime.script = [say("Yes.")]
    assert ask(room, "And now?")["text"] == "Yes."


def test_a_draft_our_rules_refuse_goes_to_a_person_and_nobody_else_is_asked(room):
    choose()
    room.fakes.runtime.script = [say(proposal(verdict="NEEDS_HUMAN", reason="A report holds all connections.", files=[], todo=["Stop the report."]))]
    until_the_fix(room)
    case = room.case()
    assert (case["state"], case["todo"]) == ("HANDED_OVER", ["Stop the report."]) and not room.github.pulls
    assert json.dumps(room.fakes.lam.calls[-1], default=str).count("ask") >= 1
