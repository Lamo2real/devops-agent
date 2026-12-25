"""A pretend Claude, bucket and voice for Help in the crew room, for `make crew-dev` and the tests.

Every request is checked against AWS's own description of the call (botocore), and so is every event the
pretend model streams, so a wrong field fails here instead of in a customer's account.

    model = FakeModel()                       answers by itself, and looks when the question asks for it
    model.script = [use("setup"), say("...")] or exactly these, one entry for each call. An exception instead of
                                              a list is raised by the call; one inside a list, in mid-stream
"""

from __future__ import annotations

import base64
import functools
import io
import json
import math
import re
import struct
import time
import wave
from types import SimpleNamespace
from typing import Any

import botocore.session
from botocore.exceptions import ClientError, EventStreamError
from botocore.validate import ParamValidator

MODEL, CLEAN_MODEL = "eu.anthropic.claude-sonnet-5-5", "eu.anthropic.claude-haiku-5-5"
HELP_ENV = {"ASSISTANT_MODEL_ID": MODEL, "ASSISTANT_CLEAN_MODEL_ID": CLEAN_MODEL, "ASSISTANT_DAILY_USD": "5",
            "ASSISTANT_VOICE_REGION": "eu-central-1", "ASSISTANT_BUCKET": "acme-pilot-help-123456789012"}
Event = dict[str, Any]


@functools.cache
def _operation(service: str, name: str) -> Any:
    return botocore.session.get_session().get_service_model(service).operation_model(name)


def check_request(service: str, name: str, request: dict[str, Any]) -> None:
    _check(request, _operation(service, name).input_shape, f"{service} {name}")


def _check(value: Any, shape: Any, what: str) -> None:
    report = ParamValidator().validate(value, shape)
    if report.has_errors():
        raise AssertionError(f"AWS would refuse this {what}: {report.generate_report()}")


def aws_error(code: str, status: int = 400, message: str = "refused", operation: str = "ConverseStream") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message},
                        "ResponseMetadata": {"HTTPStatusCode": status, "RequestId": "req-1"}}, operation)


def stream_error(code: str, message: str = "refused") -> EventStreamError:
    """An error inside a stream; AWS writes these codes with a small first letter."""
    return EventStreamError({"Error": {"Code": code, "Message": message}}, "ConverseStream")


# --- what the pretend model streams ------------------------------------------------------------

def usage(fresh: int = 1_000, out: int = 200, read: int = 0, write: int = 0) -> Event:
    return {"metadata": {"usage": {"inputTokens": fresh, "outputTokens": out, "totalTokens": fresh + out + read + write,
                                   "cacheReadInputTokens": read, "cacheWriteInputTokens": write}, "metrics": {"latencyMs": 100}}}


def say(text: str, stop: str = "end_turn", used: Event | None = None) -> list[Event]:
    words = re.findall(r"\S+\s*|\s+", text)
    return [{"messageStart": {"role": "assistant"}},
            *({"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": w}}} for w in words),
            {"contentBlockStop": {"contentBlockIndex": 0}}, {"messageStop": {"stopReason": stop}}, used or usage()]


def use(what: str, item: str = "", first: str = "", thinking: bool = True, used: Event | None = None) -> list[Event]:
    """Think a little, maybe say something, and look."""
    raw, n = json.dumps({"what": what, **({"id": item} if item else {})}), 0
    events: list[Event] = [{"messageStart": {"role": "assistant"}}]
    if thinking:
        events += [{"contentBlockDelta": {"contentBlockIndex": n, "delta": {"reasoningContent": {"text": "Let me see."}}}},
                   {"contentBlockDelta": {"contentBlockIndex": n, "delta": {"reasoningContent": {"signature": "signed"}}}},
                   {"contentBlockStop": {"contentBlockIndex": n}}]
        n += 1
    if first:
        events += [{"contentBlockDelta": {"contentBlockIndex": n, "delta": {"text": first}}}, {"contentBlockStop": {"contentBlockIndex": n}}]
        n += 1
    return [*events, {"contentBlockStart": {"contentBlockIndex": n, "start": {"toolUse": {"toolUseId": "look-1", "name": "look"}}}},
            *({"contentBlockDelta": {"contentBlockIndex": n, "delta": {"toolUse": {"input": part}}}} for part in (raw[:7], raw[7:])),
            {"contentBlockStop": {"contentBlockIndex": n}}, {"messageStop": {"stopReason": "tool_use"}}, used or usage()]


ENDS: dict[str, Any] = {
    "busy": lambda: [aws_error("ThrottlingException", 429)] * 3,
    "broken": lambda: [[*say("You can fix this here. First open Setup and")[:-2], stream_error("internalServerException")]],
    "not-ready": lambda: [aws_error("AccessDeniedException", 403, "Model access is denied.")],
    "starting": lambda: [aws_error("AccessDeniedException", 403, "Your AWS Marketplace subscription for this model is still being processed.")],
    "refused": lambda: [say("I", stop="content_filtered")],
    "cut": lambda: [say("You can fix this here.\n\n1. Open **Setup**. [[go:setup.steps]]\n2. Then", stop="max_tokens")],
    "failed": lambda: [aws_error("ValidationException", 400)],
}

ANSWER = """You can fix this here.

1. Open **Setup**. [[go:setup.steps]]
2. Open the step **Where your team hears it**. [[go:setup.messages]]
3. Press **Send a test message**, and say if it arrived.

[[guide:servicenow-tickets-preview]]"""
ADMIN = """Your admin has to fix this. Copy the text below for them.

**Copy for your admin**
Set `ALERT_EMAILS` in `project.env`, open a pull request and merge it.

[[go:setup.messages]]"""


class FakeModel:
    def __init__(self, delay: float = 0.0) -> None:
        self.delay, self.calls, self.script, self.closed = delay, [], [], 0

    def converse_stream(self, **request: Any) -> dict[str, Any]:
        check_request("bedrock-runtime", "ConverseStream", request)
        self._rules(request)
        self.calls.append(request)
        turn = self.script.pop(0) if self.script else self._answer(request)
        if isinstance(turn, BaseException):
            raise turn
        return {"stream": _Stream(self, turn)}

    def converse(self, **request: Any) -> dict[str, Any]:
        """Only the clean-up of dictation uses this one."""
        check_request("bedrock-runtime", "Converse", request)
        self.calls.append(request)
        turn = self.script.pop(0) if self.script and not isinstance(self.script[0], list) else None  # a list is for an answer
        if isinstance(turn, BaseException):
            raise turn
        said = request["messages"][-1]["content"][0]["text"].removeprefix("<dictated>\n").removesuffix("\n</dictated>")
        text = turn if isinstance(turn, str) else re.sub(r"\b(\w+)( \1\b)+", r"\1", re.sub(r"\b(?:um|uh|eh|ehm|hmm)\b,? ?", "", said, flags=re.IGNORECASE))
        return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": "end_turn",
                "usage": {"inputTokens": 300, "outputTokens": 60, "totalTokens": 360}, "metrics": {"latencyMs": 50}}

    @staticmethod
    def _rules(request: dict[str, Any]) -> None:
        """What AWS checks and its description does not say."""
        roles = [m["role"] for m in request["messages"]]
        if roles != ["user", "assistant"] * (len(roles) // 2) + ["user"]:
            raise AssertionError(f"the roles do not alternate: {roles}")
        asked: set[str] = set()
        for message in request["messages"]:
            blocks = message["content"]
            if not blocks or any("text" in b and not b["text"].strip() for b in blocks):
                raise AssertionError("an empty message or text")
            if any("document" in b for b in blocks) and not any("text" in b for b in blocks):
                raise AssertionError("a document needs a text beside it")
            answered = {b["toolResult"]["toolUseId"] for b in blocks if "toolResult" in b}
            if answered != asked:
                raise AssertionError(f"looked for {asked}, but the results are for {answered}")
            asked = {b["toolUse"]["toolUseId"] for b in blocks if "toolUse" in b}
        blocks = [b for m in request["messages"] for b in m["content"]] + request.get("system", [])
        if sum("cachePoint" in b for b in blocks) > 4:
            raise AssertionError("more than 4 cache points")

    def _answer(self, request: dict[str, Any]) -> list[Event]:
        last = request["messages"][-1]["content"]
        question = " ".join(b["text"] for b in last if "text" in b).rsplit("The question:\n", 1)[-1].lower()
        size = math.ceil(len(json.dumps(request, default=str)) / 4)
        used = usage(500, 300, *((size, 0) if len(self.calls) > 1 else (0, size)))
        if not any("toolResult" in b for b in last):
            for word, what in (("servicenow", "servicenow"), ("alarm", "alarms"), ("case", "cases"), ("left to do", "setup"), ("agent", "room")):
                if word in question:
                    return use(what, "all" if what == "cases" else "", used=used)
        if any("image" in b for b in last):
            return say(f"I see a screen of the crew room in your picture.\n\n{ANSWER}", used=used)
        return say(ADMIN if "e-mail" in question or "admin" in question else ANSWER, used=used)


class _Stream:
    def __init__(self, model: FakeModel, events: list[Any]) -> None:
        self.model, self.events = model, events

    def __iter__(self) -> Any:
        for event in self.events:
            if isinstance(event, BaseException):
                raise event
            _check(event, _operation("bedrock-runtime", "ConverseStream").output_shape.members["stream"], "event")
            if self.model.delay:
                time.sleep(self.model.delay)
            yield event

    def close(self) -> None:
        self.model.closed += 1


class FakeBucket:
    """S3 for the app's role, which may not list the bucket: a missing file is AccessDenied, not NoSuchKey."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def put_object(self, **request: Any) -> dict[str, Any]:
        check_request("s3", "PutObject", request)
        self.files[request["Key"]] = request["Body"]
        return {}

    def get_object(self, **request: Any) -> dict[str, Any]:
        check_request("s3", "GetObject", request)
        if request["Key"] not in self.files:
            raise aws_error("AccessDenied", 403, operation="GetObject")
        return {"Body": io.BytesIO(self.files[request["Key"]])}

    def delete_object(self, **request: Any) -> dict[str, Any]:
        check_request("s3", "DeleteObject", request)
        self.files.pop(request["Key"], None)
        return {}


class FakeSpeech:
    """Polly: a quiet tone, as long as the text would take."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error: Exception | None = None

    def synthesize_speech(self, **request: Any) -> dict[str, Any]:
        check_request("polly", "SynthesizeSpeech", request)
        self.calls.append(request)
        if self.error:
            raise self.error
        out = io.BytesIO()
        with wave.open(out, "wb") as sound:
            sound.setparams((1, 2, 8000, 0, "NONE", ""))
            frames = int(8000 * min(8, max(0.4, len(request["Text"]) / 15)))
            sound.writeframes(b"".join(struct.pack("<h", int(1500 * math.sin(n / 6))) for n in range(frames)))
        return {"AudioStream": io.BytesIO(out.getvalue()), "ContentType": "audio/mpeg", "RequestCharacters": len(request["Text"])}


def help_deps(delay: float = 0.0) -> dict[str, Any]:
    """What app.deps() needs for Help. .fakes holds them, to look at and to prepare."""
    model, bucket, speech = FakeModel(delay), FakeBucket(), FakeSpeech()
    return {
        "help_model": lambda: model, "help_quick": lambda: model, "help_files": lambda: bucket, "help_speech": lambda: speech,
        "help_credentials": lambda: SimpleNamespace(access_key="dev", secret_key="dev", token="dev"),
        "help_fakes": SimpleNamespace(model=model, bucket=bucket, speech=speech),
    }


def dev_help(deps: dict[str, Any], ends: str | None = None, script: list[Any] | None = None, used: float | None = None, full: bool | None = None) -> None:
    """How the next questions end (POST /api/dev/help).

    ends    one of ENDS, or limit: today's money is used up. '' is well again, with all the money back
    script  exactly these, one entry for each call: a name from ENDS, {"say": text, "stop"?: reason} or {"use": what, "first"?: text}
    used    USD used today
    full    others take the three places, or give them back
    """
    from devops_agent_lambdas import table
    from devops_agent_lambdas.crew import assistant

    if ends is not None:
        if ends not in ("", "limit", *ENDS):
            raise ValueError(f"ends: one of limit, {', '.join(ENDS)}")
        script, used = [ends] if ends in ENDS else [], assistant._limit() / 1e6 if ends == "limit" else 0
    now_ms, writes = deps["now_ms"](), []
    if script is not None:
        turns = deps["help_fakes"].model.script = []
        for entry in script:
            turns += ENDS[entry]() if isinstance(entry, str) else [
                say(entry["say"], entry.get("stop", "end_turn")) if "say" in entry else use(entry["use"], first=entry.get("first", ""))]
    if used is not None:
        writes.append({"update": ("COUNT", assistant._count_key(now_ms)), "set": {"n": int(used * 1e6)}})
    if full is not None:
        writes += [{"update": ("HELPSTATE", slot), "set": {"busyAt": now_ms if full else 0, "sub": "others" if full else ""}} for slot in assistant.SLOTS]
    if writes:
        table.db().transact(writes)


def dev_help_state(deps: dict[str, Any]) -> dict[str, Any]:
    """What reached the bucket and the voice, for the browser tests (GET /api/dev/help)."""
    fakes = deps["help_fakes"]
    return {"files": {key: base64.b64encode(data).decode() for key, data in fakes.bucket.files.items()}, "spoken": [c["Text"] for c in fakes.speech.calls]}
