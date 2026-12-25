"""Asks a tool server (MCP, over HTTPS) which tools it has, and keeps the ones that only read.

It never runs a tool. Three calls: initialize, notifications/initialized and tools/list. A server
answers with JSON or with an event stream, which it may never end. What a server says about its
tools is its own claim; people are told so, and are asked for a key that can only read.

Nothing here logs or repeats the key or the address.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from . import outbound

VERSION = "2025-06-18"
SECONDS = 10  # for all the calls together
MAX_PAGES = 10
MAX_TOOLS = 200
NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")  # AWS Ops Agent uses no tool with a longer name
EVENT_END = re.compile(rb"\r\n\r\n|\n\n|\r\r")
VISIBLE = re.compile(r"[!-~]{1,1024}")

SIGN_IN = "This server opens a sign-in window. That is not supported yet."
REFUSED = "The server did not accept this key. Check that it is complete and still valid."
MAYBE_SIGN_IN = "The server did not accept this key. If it wants a sign-in window instead, it cannot be used here yet."
NOT_THERE = "We found no tool server at this address. Check the address."
MOVED = "This address sends us on to another one. Type the final address."
NOT_PUBLIC = "This address is not on the public internet, so it cannot be used here."
NO_ANSWER = "The server did not answer in time. Check the address and try again."
BROKEN = "The server answered, but not like a tool server. Check the address."
TOO_MANY = "This server has too many tools for one connection. Ask its owner for an address with fewer."


class McpError(Exception):
    """What went wrong, in words for a person."""


@dataclass(frozen=True)
class Found:
    server: str
    tools: list[dict[str, str]]  # {name, title}: only those the server marks as reading only
    left_out: int
    bad_names: int = 0  # of those left out: they only read, but AWS does not take their name


def only_reads(tool: dict[str, Any]) -> bool:
    """Marked as reading only, and not also as destructive. No mark is a no."""
    marks = tool.get("annotations")
    return isinstance(marks, dict) and marks.get("readOnlyHint") is True and marks.get("destructiveHint") is not True


def _line(value: Any, most: int) -> str:
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", value).split())[:most] if isinstance(value, str) else ""


def _title(tool: dict[str, Any]) -> str:
    marks = tool.get("annotations")
    return _line(tool.get("title"), 80) or _line(marks.get("title") if isinstance(marks, dict) else "", 80) or tool["name"]


def _ours(message: Any, number: int) -> bool:
    return isinstance(message, dict) and message.get("id") == number and ("result" in message or "error" in message)


class _Events:
    """Finds our answer in an event stream while it comes in."""

    def __init__(self, number: int):
        self.number, self.at, self.found = number, 0, None

    def __call__(self, data: bytes) -> bool:
        while self.found is None:
            end = EVENT_END.search(data, self.at)
            if not end:
                return False
            self._read(data[self.at:end.start()])
            self.at = end.end()
        return True

    def _read(self, event: bytes) -> None:
        # Not splitlines(): it also splits at marks like U+2028, which JSON may hold inside a text.
        lines = re.split(r"\r\n|\n|\r", event.decode("utf-8", "replace"))
        text = "\n".join(line[5:].removeprefix(" ") for line in lines if line.startswith("data:"))
        try:
            message = json.loads(text)
        except ValueError:
            return
        for one in message if isinstance(message, list) else [message]:
            if _ours(one, self.number):
                self.found = one


class _Session:
    def __init__(self, url: str, headers: dict[str, str], request: Callable[..., outbound.Reply]):
        self.url, self.request = url, request
        self.headers = {**headers, "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                        "User-Agent": "crew-room"}
        self.until = time.monotonic() + SECONDS
        self.number = 0

    def _post(self, message: dict[str, Any], done: Callable[[bytes], bool]) -> outbound.Reply:
        left = self.until - time.monotonic()
        if left <= 0:
            raise McpError(NO_ANSWER)
        try:
            reply = self.request("POST", self.url, self.headers, json.dumps({"jsonrpc": "2.0", **message}).encode(),
                                 timeout=left, done=done)
        except outbound.NotPublic:
            raise McpError(NOT_PUBLIC) from None
        except outbound.Unreachable:
            raise McpError(NO_ANSWER) from None
        if reply.status in (401, 403):
            raise McpError(MAYBE_SIGN_IN if "resource_metadata" in reply.headers.get("www-authenticate", "") else REFUSED)
        if 300 <= reply.status < 400:
            raise McpError(MOVED)
        if reply.status in (404, 405, 410):
            raise McpError(NOT_THERE)
        if reply.status >= 400:
            raise McpError(NO_ANSWER if reply.status >= 500 or reply.status == 429 else BROKEN)
        return reply

    def ask(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.number += 1
        events = _Events(self.number)
        reply = self._post({"id": self.number, "method": method, "params": params}, events)
        session = reply.headers.get("mcp-session-id", "")
        if VISIBLE.fullmatch(session):
            self.headers["Mcp-Session-Id"] = session
        events(reply.body + b"\n\n")  # a stream that stopped right behind its last event
        answer = events.found
        if answer is None:
            try:
                message = json.loads(reply.body)
            except ValueError:
                raise McpError(BROKEN) from None
            answer = next((m for m in (message if isinstance(message, list) else [message]) if _ours(m, self.number)), None)
        if not answer or not isinstance(answer.get("result"), dict):
            raise McpError(BROKEN)
        return answer["result"]

    def tell(self, method: str) -> None:
        self._post({"method": method}, lambda data: True)  # there is no answer to read


def look(url: str, headers: dict[str, str], request: Callable[..., outbound.Reply] | None = None) -> Found:
    """The tools of this server that only read, by its own word. headers: the key, as the server wants it."""
    session = _Session(url, headers, request or outbound.public_request)
    hello = session.ask("initialize", {"protocolVersion": VERSION, "capabilities": {},
                                       "clientInfo": {"name": "crew-room", "version": "1"}})
    agreed = hello.get("protocolVersion")
    if not isinstance(agreed, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", agreed):
        raise McpError(BROKEN)
    session.headers["MCP-Protocol-Version"] = agreed
    session.tell("notifications/initialized")

    tools: list[dict[str, Any]] = []
    params: dict[str, Any] = {}
    for _ in range(MAX_PAGES):
        page = session.ask("tools/list", params)
        if not isinstance(page.get("tools"), list):
            raise McpError(BROKEN)
        tools += page["tools"]
        if len(tools) > MAX_TOOLS:
            raise McpError(TOO_MANY)
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor:
            break
        params = {"cursor": cursor}
    else:
        raise McpError(TOO_MANY)

    names = [t.get("name") if isinstance(t, dict) else None for t in tools]
    # Two tools with one name: only one of them may be the one that reads.
    reads = [t for t, name in zip(tools, names) if isinstance(name, str) and names.count(name) == 1 and only_reads(t)]
    good = [t for t in reads if NAME.fullmatch(t["name"])]
    info = hello.get("serverInfo")
    return Found(_line(info.get("title") or info.get("name"), 60) if isinstance(info, dict) else "",
                 [{"name": t["name"], "title": _title(t)} for t in good], len(tools) - len(good), len(reads) - len(good))
