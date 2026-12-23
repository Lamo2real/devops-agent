"""Messages in Microsoft Teams: an Adaptive Card, posted to the link of a Teams workflow.

A person makes the link in Teams (the channel's ... menu > Workflows > "Send webhook alerts to a
channel") and pastes it in the crew room. The link is a password: it is stored as plain text in
Secrets Manager (secret_name) and never appears in a log line, an exception or an answer.

Checked against Microsoft's documentation in December 2026: the message has the type 'message' with one
attachment, at most about 28 KB. Teams on a phone shows cards up to version 1.2. A TextBlock knows a
little Markdown (bold, italic, lists, links) and no HTML, and starts a new line only at an empty line.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable
from urllib.parse import urlsplit

from . import notify, outbound

HOSTS = (".api.powerplatform.com",)
OLD_HOSTS = (".logic.azure.com", ".webhook.office.com", "outlook.office.com")
MAX_BYTES = 25_000
MAX_WAIT = 3600  # seconds, whatever Teams asks for

COLORS = {notify.WORKING: "Accent", notify.FIXED: "Good", notify.NEEDS_YOU: "Attention", notify.PR_READY: "Warning",
          notify.SETTLED: "Good", notify.UPDATE: "Default", notify.TEST: "Default", notify.NOT_STARTED: "Warning"}


def check_url(url: str) -> str:
    """'' when this can be a Teams workflow link, else why not, in words for the crew room. The
    reason names the host at most, never the link."""
    url = str(url or "")
    if not url.isascii() or re.search(r"[\s\x00-\x1f\x7f\\]", url):  # urlsplit would drop a line break in silence
        return "This is not a complete link. Copy it again from Teams, without spaces."
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return "This is not a complete link. Copy it again from Teams."
    if parts.scheme != "https" or not host:
        return "The link has to start with https://. Copy it again from Teams."
    if parts.username is not None or parts.password is not None:
        return "The link must not contain a user name. Copy it again from Teams."
    if host.endswith(OLD_HOSTS):
        return "This is an old Teams link. Make a new one with the steps above."
    if not host.endswith(HOSTS) or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host):
        return f"The address {notify.clip(host, 100)} is not one of Microsoft Teams. Copy the link again from Teams."
    if port not in (None, 443):
        return "The link has an unusual port number. Copy it again from Teams."
    return ""


def secret_name(prefix: str, key: str) -> str:
    """key: the repository, or 'default' for the default channel."""
    return f"{prefix}-crew-teams-{hashlib.sha256(key.encode()).hexdigest()[:16]}"


# --- the card -----------------------------------------------------------------------------------

def escape(text: Any) -> str:
    """Text that Teams shows as it is: no bold, lists of links or disguised addresses. An underscore
    inside a word (disk_used_percent) means nothing to Teams, so it stays as it is. Teams has no code
    marks: they are left out, because a backslash before one may show on a phone."""
    text = str(text or "").replace("`", "")
    return re.sub(r"([\\*\[\]<]|~(?=~)|(?<![A-Za-z0-9])_|_(?![A-Za-z0-9]))", r"\\\1", text)


def _text(text: str, **style: Any) -> dict[str, Any]:
    return {"type": "TextBlock", "text": text, "wrap": True, **style}


def _content(note: dict[str, Any], case: dict[str, Any], found: int, rest: int) -> dict[str, Any]:
    body = [_text(notify.heading(note), size="Large", weight="Bolder", color=COLORS[notify.look(note)]),
            _text(escape(notify.headline(case, note)), weight="Bolder", spacing="Small")]
    about = notify.about(case)
    if about:
        body.append(_text(escape(about), isSubtle=True, spacing="Small"))
    for _, heading, value in notify.sections(case, note, found, rest):
        if isinstance(value, list):
            value = "\r".join(f"{n}. {escape(step)}" for n, step in enumerate(value, 1))
        else:
            value = re.sub(r"\s*\n\s*", "\n\n", escape(value))
        body += [_text(heading, weight="Bolder", spacing="Medium"), _text(value, spacing="Small")]
    body.append(_text(escape(notify.last_line(note)), isSubtle=True, size="Small", spacing="Medium"))
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.2",
            "msteams": {"width": "Full"}, "body": body}
    links = notify.links_of(case, note)
    if links:
        card["actions"] = [{"type": "Action.OpenUrl", "title": label, "url": url} for label, url in links]
    return card


def card(note: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    """The whole message for post(). What the agent found is shortened first when it is too long."""
    for found, rest in notify.CUTS:
        message = {"type": "message", "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
            "content": _content(note, case, found, rest)}]}
        if len(_bytes(message)) <= MAX_BYTES:
            break
    return message


def _bytes(message: dict[str, Any]) -> bytes:
    return json.dumps(message, ensure_ascii=False).encode("utf-8", "replace")


# --- sending -----------------------------------------------------------------------------------

def post(url: str, card: dict[str, Any], request: Callable[..., outbound.Reply] = outbound.request) -> None:
    """Send the card once. Teams answers 202 before its workflow has run, so None means accepted.
    Raises notify.NotDelivered for anything else."""
    wrong = check_url(url)
    if wrong:
        raise notify.NotDelivered(wrong)
    try:
        reply = request("POST", url, {"Content-Type": "application/json"}, _bytes(card))
    except outbound.Unreachable:
        raise notify.NotDelivered("Microsoft Teams did not answer.") from None
    if 200 <= reply.status < 300:
        return
    if reply.status == 429 or reply.status >= 500:
        wait = reply.headers.get("retry-after", "").strip()
        seconds = min(int(wait), MAX_WAIT) if re.fullmatch(r"[0-9]{1,9}", wait) else 0
        raise notify.NotDelivered(f"Microsoft Teams is busy or has a problem (error {reply.status}).", seconds)
    raise notify.NotDelivered(f"Microsoft Teams refused the message (error {reply.status}). The workflow may be turned off or "
                              "deleted. Turn it on in Teams, or make a new link and save it in the crew room.")
