"""The visible text of one AWS DevOps Agent chat answer (SendMessage event stream).

Blocks are kept in the order they start, not by index: the service can reuse an index
within one answer. Left out are reasoning and tool blocks, blocks nested under another
(a subagent's work), a block that repeats one already shown, and the chat's title,
which the service can stream as a block of its own on the first turn.
"""
from __future__ import annotations

from typing import Any

HIDDEN = {"thinking", "reasoning", "redacted_thinking", "tool_use", "tool_result"}


class ChatFailed(Exception):
    """The agent stopped without an answer; the message is its reason."""


class Answer:
    def __init__(self) -> None:
        self.blocks: list[dict[str, Any]] = []

    def add(self, event: dict[str, Any]) -> bool:
        """Take one event; True when it added text."""
        if "contentBlockStart" in event:
            start = event["contentBlockStart"]
            self.blocks.append({"index": start.get("index", 0), "type": start.get("type") or "text",
                                "nested": bool(start.get("parentId")), "text": ""})
        elif "contentBlockDelta" in event:
            delta = event["contentBlockDelta"]
            piece = (delta.get("delta") or {}).get("textDelta", {}).get("text", "")
            if piece:
                self._block(delta.get("index", 0))["text"] += piece
                return True
        elif "contentBlockStop" in event:
            stop = event["contentBlockStop"]
            block = self._block(stop.get("index", 0))
            if stop.get("type"):
                block["type"] = stop["type"]
            if stop.get("text") and not block["text"]:
                block["text"] = stop["text"]
                return True
        elif "responseFailed" in event:
            failed = event["responseFailed"]
            raise ChatFailed(failed.get("errorMessage") or failed.get("errorCode") or "responseFailed")
        return False

    def text(self, title: str = "") -> str:
        parts: list[str] = []
        for block in self.blocks:
            text = block["text"].strip()
            if not text or block["nested"] or block["type"] in HIDDEN or text == title.strip():
                continue
            if any(seen.startswith(text) for seen in parts):  # a repeat, or one still arriving
                continue
            parts.append(text)
        return "\n\n".join(parts)

    def shape(self) -> list[tuple[str, bool, int]]:
        """(type, nested, length) per block, for logs: never the text itself."""
        return [(b["type"], b["nested"], len(b["text"])) for b in self.blocks]

    def _block(self, index: int) -> dict[str, Any]:
        for block in reversed(self.blocks):
            if block["index"] == index:
                return block
        self.blocks.append({"index": index, "type": "text", "nested": False, "text": ""})
        return self.blocks[-1]
