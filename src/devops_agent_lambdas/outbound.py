"""HTTPS calls to services outside AWS (Microsoft Teams, ServiceNow, Jira).

An address can be a password (a Teams link is one), so it never appears in an exception or a
log line. Redirects are not followed: they could carry a sign-in to another host.
"""

from __future__ import annotations

import http.client
from dataclasses import dataclass, field
from urllib.parse import urlsplit

MAX_BODY = 6 * 1024 * 1024


class Unreachable(Exception):
    """No answer. maybe_sent: the other side may have acted on the request all the same, so look
    before you send it again."""

    def __init__(self, message: str, maybe_sent: bool = False):
        super().__init__(message)
        self.maybe_sent = maybe_sent


@dataclass(frozen=True)
class Reply:
    """Any answer, also 3xx, 4xx and 5xx. Header names are in lower case."""
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


def request(method: str, url: str, headers: dict[str, str] | None = None, body: bytes = b"", timeout: float = 10) -> Reply:
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port or 443
        plain = parts.scheme == "https" and bool(host) and parts.username is None and parts.password is None
    except ValueError:
        plain = False
    if not plain:
        raise ValueError("only https addresses without a user name can be called")
    connection = http.client.HTTPSConnection(host, port, timeout=timeout)
    sent = False
    try:
        connection.connect()
        sent = True  # from here on some of it may have arrived
        connection.request(method, (parts.path or "/") + (f"?{parts.query}" if parts.query else ""),
                           body=body or None, headers=headers or {})
        answer = connection.getresponse()
        data = answer.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            raise Unreachable("the answer was too large", True)
        return Reply(answer.status, {k.lower(): v for k, v in answer.getheaders()}, data)
    except (OSError, ValueError, http.client.HTTPException) as exc:  # ValueError: a line break in the address or a header
        raise Unreachable(f"no answer ({type(exc).__name__})", sent) from None
    finally:
        connection.close()
