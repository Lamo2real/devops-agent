"""A pretend Amazon Bedrock with models to choose from, for `CREW_DEV_MODELS=1 make crew-dev` and the tests.

Every request and every answer is checked against AWS's own description of the call (botocore), so a wrong
field fails here instead of in a customer's account.

    runtime = FakeRuntime()                   answers by itself: it looks first, then says something
    runtime.script = [use("metrics", {...}), say("...")]   or exactly these, one entry for each call.
                                              An exception is raised instead of answered
    bedrock = FakeBedrock()                   the list of models; bedrock.errors["ListFoundationModels"] = error(...)

The names are like those on AWS's pages. Which of them works, which waits for an administrator and which
one stops is made up, so that crew-dev has an example of every status. It says nothing about the real models.
"""

from __future__ import annotations

import functools
import io
import itertools
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable

import botocore
from botocore.exceptions import ClientError

from crew_help import _check, _operation, aws_error, check_request

REGION, ACCOUNT, PREFIX = "eu-north-1", "123456789012", "acme-pilot"
MODELS_ENV = {"MODEL_FUNCTION_NAME": f"{PREFIX}-model", "MODELS_ALLOW_GLOBAL": "false", "MODEL_TOKENS_PER_DAY": "5000000"}
# What only the model Lambda has. In crew-dev everything runs in one process.
LAMBDA_ENV = {"CREW_TABLE_NAME": "dev-crew", "MODEL_REVIEW_PROJECT_ID": "", "CODE_READER_FUNCTION_NAME": f"{PREFIX}-code-reader",
              "READER_ROLE_ARN": f"arn:aws:iam::{ACCOUNT}:role/DevOpsAgentRole-Reader-{PREFIX}"}
COMMIT = "c0ffee" + "0" * 34
FILES = {
    "README.md": "# Storefront\n",
    "terraform/storage.tf": 'resource "aws_ebs_volume" "data" {\n  size = 20\n}\n',
    "terraform/worker.tf": 'resource "aws_lambda_function" "worker" {\n  memory_size = 256\n  timeout     = 3\n}\n',
}


def _answer(service: str, name: str, answer: dict[str, Any]) -> dict[str, Any]:
    _check(answer, _operation(service, name).output_shape, f"answer of {service} {name}")
    return answer


# --- the models ----------------------------------------------------------------------------------

# (model id, name, company, where it runs, what happens when it is used). Where: region, eu, world, or legacy.
# What happens is a code of models.TEXTS, or: ready, unchecked, checking, stopped.
MODELS = [
    ("anthropic.claude-sonnet-5-5", "Claude Sonnet 5.5", "Anthropic", "eu", "ready"),
    ("anthropic.claude-haiku-5-5", "Claude Haiku 5.5", "Anthropic", "eu", "unchecked"),
    ("anthropic.claude-opus-5-5", "Claude Opus 5.5", "Anthropic", "eu", "needs-admin"),
    ("anthropic.claude-fable-5-2", "Claude Fable 5.2", "Anthropic", "eu", "needs-review"),
    ("anthropic.claude-haiku-4-5-20251001-v1:0", "Claude Haiku 4.5", "Anthropic", "eu", "needs-form"),
    ("anthropic.claude-sonnet-5-6", "Claude Sonnet 5.6", "Anthropic", "world", "ready"),
    ("anthropic.claude-opus-5-6", "Claude Opus 5.6", "Anthropic", "world", "needs-review"),
    ("amazon.ergo-1-0", "Amazon Ergo-1.0", "Amazon", "world", "ready"),
    ("amazon.nova-2-lite-v1:0", "Nova 2 Lite", "Amazon", "eu", "ready"),
    ("amazon.nova-pro-v1:0", "Nova Pro", "Amazon", "eu", "checking"),
    ("openai.gpt-oss-120b-1:0", "gpt-oss-120b", "OpenAI", "region", "ready"),
    ("openai.gpt-6-2-sol", "GPT-6.2 Sol", "OpenAI", "world", "ready"),
    ("openai.gpt-6-3-astra", "GPT-6.3 Astra", "OpenAI", "world", "ready"),
    ("mistral.magistral-small-2509", "Magistral Small 2509", "Mistral AI", "region", "stopped"),
    ("deepseek.v3.2", "DeepSeek V3.2", "DeepSeek", "region", "busy"),
    ("qwen.qwen3-235b-a22b-2507-v1:0", "Qwen3 235B A22B 2507", "Qwen", "region", "ask-aws"),
    ("qwen.qwen3-32b-v1:0", "Qwen3 32B", "Qwen", "region", "no-tools"),
    ("moonshotai.kimi-k2.5", "Kimi K2.5", "Moonshot AI", "region", "gone"),
    ("minimax.minimax-m2", "MiniMax M2", "MiniMax", "region", "not-here"),
    ("zai.glm-4.7", "GLM 4.7", "Z.AI", "region", "starting"),
    ("nvidia.nemotron-nano-3-30b", "Nemotron Nano 3 30B", "NVIDIA", "region", "needs-permissions"),
    ("example.one-v1:0", "Example One", "Example AI", "region", "failed"),
    ("example.classic-v1:0", "Example Classic", "Example AI", "legacy", "ready"),
    ("meta.llama3-2-3b-instruct-v1:0", "Llama 3.2 3B Instruct", "Meta", "legacy", "ready"),
]
# On the list of AWS, but nothing an agent can use: (id, name, company, input, output).
OTHERS = [
    ("cohere.embed-v4:0", "Embed v4", "Cohere", ["TEXT", "IMAGE"], ["EMBEDDING"]),
    ("amazon.nova-canvas-v1:0", "Nova Canvas", "Amazon", ["TEXT", "IMAGE"], ["IMAGE"]),
    ("openai.gpt-oss-safeguard-20b", "gpt-oss-safeguard-20b", "OpenAI", ["TEXT"], ["TEXT"]),
]
EU = ("eu-central-1", "eu-north-1", "eu-south-1", "eu-south-2", "eu-west-1", "eu-west-3")
ROUTES = ("eu.", "global.")
HABITS = {base: habit for base, _, _, _, habit in MODELS}


def base_of(model_id: str) -> str:
    return model_id.split(".", 1)[1] if model_id.startswith(ROUTES) else model_id


# --- answers and errors --------------------------------------------------------------------------

def _message(content: list[dict[str, Any]], stop: str, usage: dict[str, int]) -> dict[str, Any]:
    used = {"inputTokens": 1000, "outputTokens": 100, **usage}
    used.setdefault("totalTokens", sum(used.values()))
    return _answer("bedrock-runtime", "Converse", {"output": {"message": {"role": "assistant", "content": content}},
                                                   "stopReason": stop, "usage": used, "metrics": {"latencyMs": 100}})


def say(text: str, stop: str = "end_turn", **usage: int) -> dict[str, Any]:
    """An answer of Converse. usage: inputTokens, outputTokens, cacheReadInputTokens, cacheWriteInputTokens."""
    return _message([{"text": text}] if text else [], stop, usage)


_USES = itertools.count(1)


def use(name: str, given: dict[str, Any], **usage: int) -> dict[str, Any]:
    """An answer that thinks a little and asks for a tool."""
    return _message([{"reasoningContent": {"reasoningText": {"text": "Let me see.", "signature": "signed"}}},
                     {"toolUse": {"toolUseId": f"use-{next(_USES)}", "name": name, "input": given}}], "tool_use", usage)


STATUS = {"AccessDeniedException": 403, "ResourceNotFoundException": 404, "ModelTimeoutException": 408, "ModelErrorException": 424,
          "ThrottlingException": 429, "ModelNotReadyException": 429, "InternalServerException": 500, "ServiceUnavailableException": 503}


def error(code: str, message: str = "", operation: str = "Converse") -> ClientError:
    return aws_error(code, STATUS.get(code, 400), message or "refused", operation)


# code: what Converse answers when a model has this trouble
TROUBLES: dict[str, Callable[[], Any]] = {
    "needs-permissions": lambda: error("AccessDeniedException", f"User: arn:aws:sts::{ACCOUNT}:assumed-role/{PREFIX}-fn-model/{PREFIX}-model "
                                                                "is not authorized to perform: bedrock:InvokeModel"),
    "needs-admin": lambda: error("AccessDeniedException", "Model access is denied."),
    "starting": lambda: error("AccessDeniedException", "Model access is denied."),
    "ask-aws": lambda: error("AccessDeniedException", "You do not have access to this model."),
    "not-here": lambda: error("AccessDeniedException", "You do not have access to this model."),
    "needs-form": lambda: error("ResourceNotFoundException", "Model use case details have not been submitted for this account."),
    "needs-review": lambda: error("ValidationException", "This model is not available under data retention mode 'default'."),
    "gone": lambda: error("ResourceNotFoundException", "The model was not found."),
    "no-tools": lambda: error("ValidationException", "This model doesn't support tool use."),
    "busy": lambda: error("ThrottlingException", "Too many requests, please wait before trying again."),
    "failed": lambda: error("ValidationException", "The request is not valid."),
    "refused": lambda: say("", "content_filtered"),
    "used-up": lambda: say("", "max_tokens"),
    "no-answer": lambda: say("", "malformed_model_output"),
}
AVAILABLE = {"agreementAvailability": {"status": "AVAILABLE"}, "authorizationStatus": "AUTHORIZED",
             "entitlementAvailability": "AVAILABLE", "regionAvailability": "AVAILABLE"}
AVAILABILITY: dict[str, dict[str, Any]] = {
    "needs-admin": {"agreementAvailability": {"status": "NOT_AVAILABLE"}},
    "starting": {"agreementAvailability": {"status": "PENDING"}},
    "ask-aws": {"entitlementAvailability": "NOT_AVAILABLE"},
    "not-here": {"regionAvailability": "NOT_AVAILABLE"},
}


# --- Bedrock -------------------------------------------------------------------------------------

class FakeBedrock:
    """The lists. Profiles come a few at a time, so that whoever forgets the next page finds out."""

    PAGE = 4

    def __init__(self, region: str = REGION) -> None:
        self.region, self.errors, self.calls = region, {}, []  # type: ignore[var-annotated]
        self.habits = dict(HABITS)
        self.ends = ""  # a code: every model has this trouble

    def _call(self, name: str, request: dict[str, Any]) -> None:
        check_request("bedrock", name, request)
        self.calls.append((name, request))
        failed = self.errors.get(name) or self.errors.get(botocore.xform_name(name))
        if failed:
            raise failed

    def list_foundation_models(self, **request: Any) -> dict[str, Any]:
        self._call("ListFoundationModels", request)
        now, found = datetime.now(timezone.utc), []
        rows = [(base, name, company, ["TEXT"], ["TEXT"], where) for base, name, company, where, _ in MODELS]
        for base, name, company, given, made, where in [*rows, *((*o, "region") for o in OTHERS)]:
            life: dict[str, Any] = {"status": "ACTIVE"}
            if where == "legacy":
                life = {"status": "LEGACY", "legacyTime": now - timedelta(days=60), "endOfLifeTime": now + timedelta(days=95)}
            if request.get("byOutputModality") in (None, *made):
                found.append({"modelArn": f"arn:aws:bedrock:{self.region}::foundation-model/{base}", "modelId": base, "modelName": name,
                              "providerName": company, "inputModalities": given, "outputModalities": made, "responseStreamingSupported": True,
                              "customizationsSupported": [], "modelLifecycle": life,
                              "inferenceTypesSupported": ["ON_DEMAND" if where in ("region", "legacy") else "INFERENCE_PROFILE"]})
        return _answer("bedrock", "ListFoundationModels", {"modelSummaries": found})

    def list_inference_profiles(self, **request: Any) -> dict[str, Any]:
        self._call("ListInferenceProfiles", request)
        found = []
        for base, name, _, where, _ in MODELS:
            if where not in ("eu", "world"):
                continue
            profile = f"{'eu' if where == 'eu' else 'global'}.{base}"
            places = EU if where == "eu" else ("", self.region)
            found.append({"inferenceProfileId": profile, "inferenceProfileName": f"{'EU' if where == 'eu' else 'GLOBAL'} {name}",
                          "inferenceProfileArn": f"arn:aws:bedrock:{self.region}:{ACCOUNT}:inference-profile/{profile}",
                          "models": [{"modelArn": f"arn:aws:bedrock:{place}::foundation-model/{base}"} for place in places],
                          "status": "ACTIVE", "type": "SYSTEM_DEFINED"})
        if request.get("typeEquals") == "APPLICATION":
            found = []
        at, size = int(request.get("nextToken") or 0), min(self.PAGE, request.get("maxResults") or self.PAGE)
        more = {"nextToken": str(at + size)} if at + size < len(found) else {}
        return _answer("bedrock", "ListInferenceProfiles", {"inferenceProfileSummaries": found[at:at + size], **more})

    def get_foundation_model_availability(self, **request: Any) -> dict[str, Any]:
        self._call("GetFoundationModelAvailability", request)
        base = request["modelId"]
        if base not in self.habits:
            raise error("ResourceNotFoundException", "The model was not found.", "GetFoundationModelAvailability")
        return _answer("bedrock", "GetFoundationModelAvailability",
                       {"modelId": base, **AVAILABLE, **AVAILABILITY.get(self.ends or self.habits[base], {})})


class FakeRuntime:
    """Converse. Without a script a model does what HABITS says, or `ends` when it is set."""

    def __init__(self, delay: float = 0.0) -> None:
        self.script: list[Any] = []
        self.calls: list[dict[str, Any]] = []
        self.habits = dict(HABITS)
        self.ends, self.delay = "", delay

    def converse(self, **request: Any) -> dict[str, Any]:
        check_request("bedrock-runtime", "Converse", request)
        self._rules(request)
        self.calls.append(json.loads(json.dumps(request)))  # the loop goes on with the same list
        if self.delay:
            time.sleep(self.delay)
        if self.script:
            turn = self.script.pop(0)
        else:
            trouble = TROUBLES.get(self.ends or self.habits.get(base_of(request["modelId"]), "gone"))
            turn = trouble() if trouble else self._by_itself(request)
        if isinstance(turn, BaseException):
            raise turn
        return _answer("bedrock-runtime", "Converse", turn)

    @staticmethod
    def _rules(request: dict[str, Any]) -> None:
        """What AWS checks and its description does not say, and what our contract forbids."""
        roles = [m["role"] for m in request["messages"]]
        if roles != ["user", "assistant"] * (len(roles) // 2) + ["user"]:
            raise AssertionError(f"the roles do not alternate: {roles}")
        asked: list[str] = []
        blocks = [b for m in request["messages"] for b in m["content"]]
        for message in request["messages"]:
            if not message["content"] or any("text" in b and not b["text"].strip() for b in message["content"]):
                raise AssertionError("an empty message or text")
            if [b["toolResult"]["toolUseId"] for b in message["content"] if "toolResult" in b] != asked:
                raise AssertionError(f"the results do not answer {asked}")
            asked = [b["toolUse"]["toolUseId"] for b in message["content"] if "toolUse" in b]
        if any("toolUse" in b or "toolResult" in b for b in blocks) and "toolConfig" not in request:
            raise AssertionError("toolConfig is needed while the messages hold tools")
        if set(request.get("inferenceConfig", {})) - {"maxTokens"}:
            raise AssertionError("only maxTokens is sent")

    def _by_itself(self, request: dict[str, Any]) -> dict[str, Any]:
        tools = [t["toolSpec"]["name"] for t in request.get("toolConfig", {}).get("tools", []) if "toolSpec" in t]
        if "ping" in tools:
            return use("ping", {"word": "ok"}, inputTokens=300, outputTokens=30)
        messages = request["messages"]
        start = max((n for n, m in enumerate(messages) if m["role"] == "user" and not any("toolResult" in b for b in m["content"])), default=0)
        question = " ".join(b["text"] for b in messages[start]["content"] if "text" in b)
        looked = sum("toolResult" in b for m in messages[start:] for b in m["content"])
        last = " ".join(b["text"] for b in request.get("system", []) if "text" in b)
        size = {"inputTokens": len(json.dumps(messages)) // 4 + 500}
        draft = '"verdict"' in question
        plan = [(n, g) for n, g in (DRAFT_PLAN if draft else CHAT_PLAN) if n in tools]
        if looked < len(plan) and "No more tools are possible" not in last:
            return use(*plan[looked], **size)
        return say(NO_FIX if draft else CHAT_ANSWER, outputTokens=300, **size)


CHAT_PLAN = [("alarm", {}), ("metrics", {"namespace": "AWS/SQS", "metric": "ApproximateAgeOfOldestMessage", "stat": "Maximum",
                                         "dimensions": [{"name": "QueueName", "value": "orders"}]}),
             ("code_read", {"path": "terraform/worker.tf"})]
DRAFT_PLAN = [("code_list", {"under": "terraform/"}), ("code_read", {"path": "terraform/worker.tf"})]
CHAT_ANSWER = """The oldest order waits **14 minutes**. The limit is 10.

1. The worker has 256 MB of memory and stops after 3 seconds.
2. The queue began to grow at the last deploy.

I only looked. A bigger `memory_size` in `terraform/worker.tf` is worth a try."""
NO_FIX = "```json\n" + json.dumps({"verdict": "NO_CODE_FIX", "reason": "It was one short peak, and it is over.",
                                   "found": "The queue was long for 6 minutes.", "todo": ["Look again if it comes back."]}) + "\n```"


# --- what the tools read -------------------------------------------------------------------------

def _seen(service: str, name: str, request: dict[str, Any]) -> dict[str, Any]:
    """What AWS answers. Whatever is not here is an empty answer."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    if name == "DescribeAlarms":
        return {"MetricAlarms": [{"AlarmName": n, "AlarmArn": f"arn:aws:cloudwatch:{REGION}:{ACCOUNT}:alarm:{n}", "StateValue": "ALARM",
                                  "StateReason": "The oldest message is 14 minutes old, past the limit of 10.", "StateUpdatedTimestamp": now,
                                  "Namespace": "AWS/SQS", "MetricName": "ApproximateAgeOfOldestMessage", "Threshold": 600.0}
                                 for n in request.get("AlarmNames") or ["leaderboard-queue-age"]]}
    if name == "GetMetricData":
        times = [now - timedelta(minutes=5 * n) for n in range(6)]
        return {"MetricDataResults": [{"Id": q["Id"], "Label": q["Id"], "StatusCode": "Complete", "Timestamps": times,
                                       "Values": [840.0, 700.0, 520.0, 300.0, 60.0, 5.0]} for q in request["MetricDataQueries"]]}
    if name == "DescribeLogGroups":
        group = (request.get("logGroupNamePrefix") or "/aws/lambda/") + ("" if request.get("logGroupNamePrefix", "").endswith("worker") else "worker")
        return {"logGroups": [{"logGroupName": group, "arn": f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:{group}:*", "storedBytes": 1000}]}
    if name == "StartQuery":
        return {"queryId": "query-1"}
    if name == "GetQueryResults":
        return {"status": "Complete", "statistics": {"recordsMatched": 1.0, "recordsScanned": 900.0, "bytesScanned": 250_000.0},
                "results": [[{"field": "@timestamp", "value": now.strftime("%Y-%m-%d %H:%M:%S.000")},
                             {"field": "@message", "value": "Task timed out after 3.00 seconds"}]]}
    if name == "StopQuery":
        return {"success": True}
    if name == "LookupEvents":
        return {"Events": [{"EventId": "event-1", "EventName": "UpdateFunctionCode20150331v2", "EventTime": now - timedelta(minutes=30),
                            "EventSource": "lambda.amazonaws.com", "Username": "deploy"}]}
    if name == "GetFunctionConfiguration":
        return {"FunctionName": request["FunctionName"], "MemorySize": 256, "Timeout": 3, "Runtime": "python3.13",
                "Environment": {"Variables": {"DATABASE_PASSWORD": "never-shown"}}}
    if name == "GetQueueUrl":
        return {"QueueUrl": f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{request['QueueName']}"}
    if name == "GetQueueAttributes":
        return {"Attributes": {"ApproximateNumberOfMessages": "5200", "VisibilityTimeout": "30"}}
    return {}


class _Service:
    """A boto3 client by its operations, also through its paginators."""

    def __init__(self, service: str, calls: list[tuple[str, str, dict[str, Any]]], errors: dict[str, Exception]) -> None:
        self._service, self._calls, self._errors = service, calls, errors
        self._names = {botocore.xform_name(n): n for n in _model(service).operation_names}

    def __getattr__(self, method: str) -> Callable[..., dict[str, Any]]:
        if method.startswith("_") or method not in self._names:
            raise AttributeError(f"{self._service} has no {method}")
        name = self._names[method]

        def call(**request: Any) -> dict[str, Any]:
            check_request(self._service, name, request)
            self._calls.append((self._service, name, request))
            if name in self._errors:
                raise self._errors[name]
            return _answer(self._service, name, _seen(self._service, name, request))
        return call

    def get_paginator(self, method: str) -> Any:
        def paginate(PaginationConfig: Any = None, **request: Any) -> list[dict[str, Any]]:  # noqa: N803 - boto3's name
            return [getattr(self, method)(**request)]
        return SimpleNamespace(paginate=paginate)


@functools.cache
def _model(service: str) -> Any:
    import botocore.session
    return botocore.session.get_session().get_service_model(service)


class FakeReaderAws:
    """What the read-only role sees: aws("cloudwatch").describe_alarms(...). .calls are (service, operation, request)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.errors: dict[str, Exception] = {}  # by operation, like GetMetricData

    def __call__(self, service: str) -> Any:
        return _Service(service, self.calls, self.errors)


def fake_code(event: dict[str, Any]) -> dict[str, Any]:
    """The code reader, with the few files of FILES."""
    if set(event) == {"list"}:
        under = event["list"].get("under", "")
        return {"ok": True, "commit": event["list"].get("commit") or COMMIT, "paths": sorted(p for p in FILES if p.startswith(under)), "cut": False}
    if set(event) != {"read"}:
        raise ValueError("list or read")
    path = event["read"]["path"]
    if path.startswith("/") or ".." in path or "\\" in path or re.search(r"(^|/)\.env($|[./-])|\.tfstate($|\.)|\.(pem|key)$", path, re.IGNORECASE):
        return {"ok": False, "code": "not-allowed"}
    if path not in FILES:
        return {"ok": False, "code": "not-found"}
    return {"ok": True, "commit": event["read"].get("commit") or COMMIT, "path": path, "text": FILES[path], "cut": False}


class FakeLambda:
    """Invoke, for the code reader and for the model Lambda itself."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def invoke(self, **request: Any) -> dict[str, Any]:
        check_request("lambda", "Invoke", request)
        self.calls.append(request)
        given, name, waits = json.loads(request["Payload"]), request["FunctionName"], request.get("InvocationType") != "Event"
        if name.endswith("-code-reader"):
            answer = fake_code(given)
        elif name.endswith("-model"):
            if not waits:
                invoke_model(given)
                return {"StatusCode": 202}
            from devops_agent_lambdas import model_lambda
            answer = json.loads(json.dumps(model_lambda.handler(given, None)))
        else:
            raise AssertionError(f"nobody calls {name}")
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(answer).encode())}


# --- crew-dev ------------------------------------------------------------------------------------

def invoke_model(payload: dict[str, Any]) -> None:
    """The model Lambda, in a thread, as an Event invocation would run it."""
    from devops_agent_lambdas import model_lambda

    threading.Thread(target=model_lambda.handler, args=(payload, None), daemon=True).start()


def turn_on(deps: dict[str, Any], delay: float = 0.0) -> SimpleNamespace:
    """The switch on, and the model Lambda in front of the fakes. They are in deps["models_fakes"] too."""
    from devops_agent_lambdas import model_lambda, model_tools

    os.environ.update({**MODELS_ENV, **LAMBDA_ENV})
    fakes = SimpleNamespace(bedrock=FakeBedrock(), runtime=FakeRuntime(delay), aws=FakeReaderAws(), lam=FakeLambda(), outcome="")
    model_lambda._CLIENTS.clear()
    model_lambda._CLIENTS.update({"bedrock": fakes.bedrock, "bedrock-runtime": fakes.runtime, "lambda": fakes.lam})
    model_tools.reader = lambda role_arn: fakes.aws
    deps.update(invoke_model=invoke_model, models_fakes=fakes)
    return fakes


def seed(deps: dict[str, Any]) -> None:
    """The list, and one model in every status. Two of the sample agents have a model of their own."""
    from devops_agent_lambdas import models, table

    now = deps["now_ms"]()
    models.refresh(deps["models_fakes"].bedrock, now)
    lines = {line["baseId"]: line for line in models.stored()["models"]}
    writes = []
    for base, line in lines.items():
        habit = HABITS[base]
        if habit == "unchecked":
            continue
        # As in the contract: AWS still turning a model on is busy with the code starting, and so is a check that failed.
        status = {"starting": "busy", "failed": "busy", "checking": "unchecked", "stopped": "ready"}.get(habit, habit)
        writes.append({"put": {"pk": "MODEL", "sk": line["id"], "status": status, "code": "" if status in ("ready", "unchecked") else habit,
                               "checkedAt": 0 if habit == "checking" else now, "checkingAt": now if habit == "checking" else 0,
                               "stoppedAt": now if habit == "stopped" else 0, "stoppedCode": "busy" if habit == "stopped" else "",
                               "failedInARow": 3 if habit == "stopped" else 0, "toldStopped": 0, "toldLegacy": 0}})
    agents = sorted(table.db().query("AGENT"), key=lambda a: a["createdAt"])
    for agent, base in zip(agents, ("anthropic.claude-sonnet-5-5", "example.classic-v1:0")):
        if "model" not in agent:  # a second time, a person may have chosen something else
            line = lines[base]
            writes.append({"update": ("AGENT", agent["id"]), "set": {"model": line["id"], "modelName": line["name"],
                                                                     "modelSetBy": "operator@example.com", "modelSetAt": now}})
    table.db().transact(writes)


OUTCOMES = ("too-slow", "no-tools", "paused", "not-set")  # Bedrock has no answer for these: the loop ends with them


def outcomes(fakes: SimpleNamespace) -> None:
    """Lets fakes.outcome end every run of the loop. Only for crew-dev."""
    from devops_agent_lambdas import model_loop

    real = model_loop.run

    def run(*args: Any, **more: Any) -> Any:
        if fakes.outcome:
            return model_loop.Outcome(ok=False, text="", code=fakes.outcome, steps=0,
                                      tokens=dict.fromkeys(("in", "out", "cached", "written", "counted"), 0))
        return real(*args, **more)
    model_loop.run = run


def dev_models(deps: dict[str, Any], ends: str = "") -> None:
    """How the next answers and checks end (POST /api/dev/models): a code of models.TEXTS. '' is well again."""
    from devops_agent_lambdas import models, table

    if ends and ends not in models.TEXTS:
        raise ValueError(f"ends: one of {', '.join(models.TEXTS)}")
    fakes, now = deps["models_fakes"], deps["now_ms"]()
    os.environ.update(MODELS_ENV)
    fakes.runtime.ends = fakes.bedrock.ends = ends if ends in TROUBLES and ends not in OUTCOMES else ""
    fakes.outcome = ends if ends in OUTCOMES else ""
    today = ("COUNT", datetime.fromtimestamp(now / 1000, timezone.utc).strftime("%Y-%m-%d") + "#model-tokens")
    if ends == "off":
        del os.environ["MODEL_FUNCTION_NAME"]
    elif ends == "day-limit":
        most = int(MODELS_ENV["MODEL_TOKENS_PER_DAY"])
        table.db().transact([{"update": today, "set": {"used": most, "chat": most // 2}}])
    elif ends == "stopped":
        chosen = {a["model"] for a in table.db().query("AGENT") if a.get("model")}
        if chosen:
            table.db().transact([{"update": ("MODEL", m), "set": {"stoppedAt": now, "stoppedCode": "busy"}} for m in sorted(chosen)])
    elif not ends:
        table.db().transact([{"delete": today}])
        seed(deps)
