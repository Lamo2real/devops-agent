"""Tool servers (MCP) that exist only here: the answers of a server at the level of HTTP, for the tests
and for `make crew-dev`. Any key works, except one that contains "wrong"."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from devops_agent_lambdas import outbound

READS = {"readOnlyHint": True}


def tool(name: str, title: str = "", **marks: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"name": name, "description": f"{name} (simulated)", "inputSchema": {"type": "object"}}
    if title:
        out["title"] = title
    if marks:
        out["annotations"] = marks
    return out


DOCS = [tool("search_pages", "Search the pages", **READS), tool("read_page", "Read a page", **READS),
        tool("list_spaces", "List the spaces", **READS), tool("create_page", "Create a page", readOnlyHint=False),
        tool("delete_page", "Delete a page", destructiveHint=True), tool("send_comment", "Send a comment"),
        tool("odd", "Says both", readOnlyHint=True, destructiveHint=True)]
METRICS = [tool("query_metrics", "Look up numbers", **READS), tool("list_dashboards", "List dashboards", **READS)]


class ToolServers:
    """Answers mcp.look() in place of outbound.public_request()."""

    def __init__(self) -> None:
        self.tools: dict[str, list[dict[str, Any]]] = {
            "docs.example.com": DOCS, "metrics.example.com": METRICS, "writes.example.com": [tool("delete_all", destructiveHint=True)]}
        self.calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []  # (address, headers, message)
        self.per_page = 5

    def request(self, method: str, url: str, headers: dict[str, str], body: bytes, timeout: float, done: Any) -> outbound.Reply:
        message, host = json.loads(body), urlsplit(url).hostname or ""
        self.calls.append((url, dict(headers), message))
        if host == "signin.example.com":
            return outbound.Reply(401, {"www-authenticate": 'Bearer resource_metadata="https://signin.example.com/.well-known/x"'})
        if host == "internal.example.com":
            raise outbound.NotPublic("the address is not on the public internet")
        if host not in self.tools:
            raise outbound.Unreachable("no such address")
        if any("wrong" in v for v in headers.values()):
            return outbound.Reply(401)
        if "id" not in message:
            return outbound.Reply(202)
        result: dict[str, Any] = {}
        if message["method"] == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": host.split(".")[0], "version": "1"}}
        elif message["method"] == "tools/list":
            at = int(message["params"].get("cursor") or 0)
            result = {"tools": self.tools[host][at:at + self.per_page]}
            if at + self.per_page < len(self.tools[host]):
                result["nextCursor"] = str(at + self.per_page)
        answer = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
        if host == "metrics.example.com":  # this one answers with events
            data = f"event: message\ndata: {answer}\n\n".encode()
            done(data)
            return outbound.Reply(200, {"content-type": "text/event-stream", "mcp-session-id": "s-1"}, data)
        return outbound.Reply(200, {"content-type": "application/json", "mcp-session-id": "s-1"}, answer.encode())
