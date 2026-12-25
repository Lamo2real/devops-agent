"""One answer of a named model on Amazon Bedrock: it asks for tools, gets their results, and answers.

The tools only read (model_tools.py). Each answer has limits: steps, time, the size of the conversation and
counted tokens. At a limit the model gets one last turn to say what it knows. Nothing here is stored, and
questions, answers and AWS's error messages are never logged.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from botocore.exceptions import BotoCoreError, ClientError, ReadTimeoutError

from . import model_limits, model_tools, models

LOG = logging.getLogger(__name__)
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

LIMITS = {"chat": {"steps": 20, "counted": 600_000}, "ask": {"steps": 20, "counted": 1_000_000}}
CONTEXT_TOKENS = 150_000
MAX_TOKENS = 8_000
NEXT_RESULT_TOKENS = 5_000    # kept free for one more tool result: 12 KB at most
LAST_TURN_TOKENS = 100        # the words of the last turn, and what stands around a tool result
KEEP_QUESTION = 8_000         # characters of the newest question that are never cut (model_lambda.QUESTION_MOST)
LAST_SECONDS = 45             # kept for the last turn
LEAST_SECONDS = 10            # a call with less time than this is not worth sending
BUSY_WAITS = (2, 5, 15)
LAST_TURN = "Answer now with what you have. No more tools are possible."
READING, WRITING = "Reading the question", "Writing the answer"
CACHE_POINT = {"cachePoint": {"type": "default"}}
# Only these take the status of a tool result (AWS's documentation of ToolResultBlock).
TAKES_STATUS = {"Anthropic", "Amazon"}
STOPS = {"max_tokens": "used-up", "model_context_window_exceeded": "used-up", "guardrail_intervened": "refused",
         "content_filtered": "refused", "malformed_model_output": "no-answer", "malformed_tool_use": "no-answer"}
# After these the model may have worked, and AWS may charge for it: the booking stays.
MAYBE_CHARGED = {"ModelTimeoutException", "ModelErrorException", "InternalServerException"}


def _no_tokens() -> dict[str, int]:
    return {"in": 0, "out": 0, "cached": 0, "written": 0, "counted": 0}


@dataclass
class Outcome:
    ok: bool
    text: str = ""            # with ok False: what the model had so far
    code: str = ""
    steps: int = 0
    tokens: dict[str, int] = field(default_factory=_no_tokens)


class _Stop(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def turns(lines: list[dict[str, str]]) -> list[dict[str, Any]]:
    """[{role: person|agent, text}] as messages: the first is a person's, and the roles take turns."""
    found: list[dict[str, Any]] = []
    for line in lines:
        text, role = (line.get("text") or "").strip(), "user" if line.get("role") == "person" else "assistant"
        if not text or (not found and role == "assistant"):
            continue
        if found and found[-1]["role"] == role:
            found[-1]["content"][0]["text"] += "\n\n" + text
        else:
            found.append({"role": role, "content": [{"text": text}]})
    return found


def _cut(text: str, tokens: int) -> str:
    """The beginning of a tool result that fits into so many tokens, still between its tags."""
    size = model_limits.tokens_in(text)
    if size <= tokens:
        return text
    end = model_tools.CUT + (model_tools.CLOSE if text.endswith(model_tools.CLOSE) else "")
    return text[:max(len(model_tools.OPEN), len(text) * max(tokens, 0) // size - len(end))] + end


def _text(content: list[dict[str, Any]]) -> str:
    return "\n\n".join(b["text"].strip() for b in content if (b.get("text") or "").strip())


class _Run:
    def __init__(self, model: dict[str, Any], system: str, messages: list[dict[str, Any]], ctx: Any, deadline: float,
                 runtime: Any, bedrock: Any, clock: Callable[[], float], sleep: Callable[[float], None]):
        self.model, self.system, self.messages, self.ctx = model, system, list(messages), ctx
        self.deadline, self.runtime, self.bedrock, self.clock, self.sleep = deadline, runtime, bedrock, clock, sleep
        self.entry = models.entry(model["name"])
        self.tools = model_tools.specs(ctx.kind, ctx.code is not None)
        self.tokens = _no_tokens()
        self.steps = 0
        self.max_tokens = models.most_out(self.entry, MAX_TOKENS)
        # What still fits next to the longest answer, and when to stop looking things up.
        self.room = self.entry["context"] - self.max_tokens
        self.most = min(CONTEXT_TOKENS, self.room - NEXT_RESULT_TOKENS)
        self.context = self.size()
        if ctx.kind == "chat":
            self.shorten()
        self.said = ""

    def size(self) -> int:
        return model_limits.tokens_in([self.system, self.messages, self.tools])

    def shorten(self) -> None:
        """Leaves out the oldest lines of a chat that would fill more than half of what the model can hold."""
        while self.context > self.most // 2 and len(self.messages) > 1:
            del self.messages[:2]  # a question and its answer, so that a person still begins
            self.context = self.size()
        over = self.context - self.most // 2
        if over > 0:  # several questions without an answer between them are one message, the newest at its end
            text = self.messages[0]["content"][0]["text"]
            keep = max(KEEP_QUESTION, len(text) - 3 * over)
            self.messages = [{"role": "user", "content": [{"text": text[-keep:]}]}]
            self.context = self.size()

    def left(self) -> float:
        return self.deadline - self.clock()

    def limit(self) -> str:
        """The code of the limit that is reached, or ""."""
        if self.left() < LAST_SECONDS:
            return "too-slow"
        most = LIMITS[self.ctx.kind]
        if self.steps >= most["steps"] or self.tokens["counted"] >= most["counted"] or self.context >= self.most:
            return "used-up"
        return ""

    def request(self, last: bool) -> dict[str, Any]:
        cache = [CACHE_POINT] if self.entry.get("cachePoint") else []
        project = os.environ.get("MODEL_REVIEW_PROJECT_ID", "") if self.entry.get("review") else ""
        newest = self.messages[-1]
        return {
            "modelId": self.model["id"],
            # The last words go here: some models refuse a message that holds both a tool result and text.
            "system": [{"text": self.system}, *cache, *([{"text": LAST_TURN}] if last else [])],
            "messages": [*self.messages[:-1], {**newest, "content": [*newest["content"], *cache]}],
            "toolConfig": {"tools": self.tools, "toolChoice": {"auto": {}}},
            "inferenceConfig": {"maxTokens": self.max_tokens},
            **({"projectIdentifier": project} if project else {}),
        }

    def call(self, last: bool) -> dict[str, Any]:
        """One turn. A busy model is asked again after a wait, as long as there is time."""
        request = self.request(last)
        size = model_limits.estimate(request)
        waits = list(BUSY_WAITS)
        while True:
            if self.left() < LEAST_SECONDS:
                raise _Stop("too-slow")
            day = model_limits.book(self.ctx.kind, size)
            if not day:
                raise _Stop("day-limit")
            try:
                answer = self.runtime.converse(**request)
            except (ClientError, BotoCoreError) as exc:
                error = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else type(exc).__name__
                LOG.warning("model %s: %s", self.model["id"], error)
                if isinstance(exc, ClientError) and error not in MAYBE_CHARGED:
                    self.settle(day, size, 0)
                code = models.why(exc, self.bedrock, self.model.get("baseId", ""))
                if code != "busy":
                    raise _Stop(code) from exc
                if not waits or self.left() - waits[0] < LEAST_SECONDS:
                    raise _Stop("too-slow" if isinstance(exc, ReadTimeoutError) else "busy") from exc
                self.sleep(waits.pop(0))
                continue
            self.steps += 1
            self.count(answer.get("usage") or {}, day, size)
            return answer

    def count(self, usage: dict[str, Any], day: str, booked: int) -> None:
        if not {"inputTokens", "outputTokens"} <= usage.keys():  # keep the booking against both limits
            self.tokens["counted"] += booked
            return
        real = model_limits.counted(usage)
        for name, key in (("in", "inputTokens"), ("out", "outputTokens"), ("cached", "cacheReadInputTokens"),
                          ("written", "cacheWriteInputTokens")):
            self.tokens[name] += int(usage.get(key) or 0)
        self.tokens["counted"] += real
        self.context = sum(int(usage.get(key) or 0) for key in (
            "inputTokens", "outputTokens", "cacheReadInputTokens", "cacheWriteInputTokens"))
        self.settle(day, booked, real)
        model_limits.metric(CountedTokens=real)

    def settle(self, day: str, booked: int, real: int) -> None:
        try:
            model_limits.settle(self.ctx.kind, day, booked, real)
        except (ClientError, BotoCoreError) as exc:  # too much stays booked, which is the safe side
            LOG.warning("could not correct the count of tokens: %s", type(exc).__name__)

    def use(self, content: list[dict[str, Any]], asked: list[dict[str, Any]], progress: Callable[[str], None]) -> None:
        """Runs the tools the model asked for, and adds its turn and their results to the conversation."""
        # Everything goes back as it came, reasoning too. Only empty text is left out: models refuse it.
        self.messages.append({"role": "assistant", "content": [
            b for b in content if "text" not in b or b["text"].strip()]})
        results: list[dict[str, Any]] = []
        for n, tool in enumerate(asked):
            progress(model_tools.doing(tool["name"]))
            result = model_tools.run(tool["name"], tool.get("input") or {}, self.ctx)
            # Several results can be too much together: each gets its share of the room that is left.
            share = (self.room - LAST_TURN_TOKENS - self.context) // (len(asked) - n)
            failed = not result.ok and self.model.get("company") in TAKES_STATUS
            results.append({"toolResult": {"toolUseId": tool["toolUseId"], "content": [{"text": _cut(result.text, share - LAST_TURN_TOKENS)}],
                                           **({"status": "error"} if failed else {})}})
            self.context += model_limits.tokens_in(results[-1])
        self.messages.append({"role": "user", "content": results})

    def answer(self, progress: Callable[[str], None], stopped: Callable[[], str]) -> str:
        progress(READING)
        while True:
            code = stopped()
            if code:
                raise _Stop(code)
            limit = self.limit()
            if limit:
                progress(WRITING)
            reply = self.call(bool(limit))
            content = ((reply.get("output") or {}).get("message") or {}).get("content") or []
            why = reply.get("stopReason", "")
            text = _text(content)
            self.said = text or self.said
            if why in STOPS:
                raise _Stop(STOPS[why])
            asked = [b["toolUse"] for b in content if "toolUse" in b]
            if limit and asked:  # what it wrote says what it wanted to do next: that is no answer
                raise _Stop(limit)
            if limit or not asked:
                if text:
                    return text
                raise _Stop(limit or "no-answer")
            self.use(content, asked, progress)


def run(model: dict[str, Any], system: str, messages: list[dict[str, Any]], ctx: Any, seconds: float, *,
        runtime: Any, progress: Callable[[str], None] = lambda words: None, stopped: Callable[[], str] = lambda: "",
        bedrock: Any = None, clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep) -> Outcome:
    """model is a line of the stored list. progress hears what the model does now. stopped is asked before
    every step, and a code from it ends the run. An error of AWS becomes a code, never an exception."""
    deadline = clock() + seconds
    ctx.stop_at = deadline - LAST_SECONDS
    work = _Run(model, system, messages, ctx, deadline, runtime, bedrock, clock, sleep)
    text = code = ""
    try:
        text = work.answer(progress, stopped)
    except _Stop as stop:
        text, code = work.said, stop.code
    except (ClientError, BotoCoreError) as exc:  # not the model: our own table
        LOG.error("the answer broke off: %s", type(exc).__name__)
        text, code = work.said, "failed"
    if ctx.log_bytes:
        model_limits.metric(LogBytes=ctx.log_bytes)
    LOG.info("model %s, %s: %s after %d steps, %s", model["id"], ctx.kind, code or "answered", work.steps, work.tokens)
    return Outcome(not code, text, code, work.steps, work.tokens)
