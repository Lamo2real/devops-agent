"""HTTPS calls to services outside AWS (Microsoft Teams, ServiceNow, Jira, tool servers).

An address can be a password (a Teams link is one), so it never appears in an exception or a
log line. Redirects are not followed: they could carry a sign-in to another host.

request() is for hosts we know. public_request() is for an address that a person typed: it can
only reach the public internet, never this network or the machine itself.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlsplit

MAX_BODY = 6 * 1024 * 1024


class Unreachable(Exception):
    """No answer. maybe_sent: the other side may have acted on the request all the same, so look
    before you send it again."""

    def __init__(self, message: str, maybe_sent: bool = False):
        super().__init__(message)
        self.maybe_sent = maybe_sent


class NotPublic(ValueError):
    """The address is not one on the public internet, so it was not called."""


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


# --- addresses that a person typed ------------------------------------------------------------

NAT64 = ipaddress.ip_network("64:ff9b::/96")


def is_public(address: str) -> bool:
    """Is this IP address on the public internet? An IPv4 address inside an IPv6 one counts as itself."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        inside = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if inside is None and ip in NAT64:
            inside = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inside is not None:
            return is_public(str(inside))
        if ip.is_site_local or int(ip) < 1 << 32:  # the last: the old form of an IPv4 address
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def resolve(host: str) -> list[str]:
    return [str(found[4][0]) for found in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]


class _Checked(http.client.HTTPSConnection):
    """Goes to the address that was checked, while TLS still proves the name. Looking the name up a second
    time could give another address."""

    def __init__(self, host: str, address: str, timeout: float):
        super().__init__(host, 443, timeout=timeout)
        self.address = address

    def connect(self) -> None:
        plain = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(plain, server_hostname=self.host, do_handshake_on_connect=False)
        except BaseException:
            plain.close()
            raise


def _cut(sock: socket.socket) -> None:
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)  # wakes up a read that is still waiting
    except OSError:
        pass


def public_request(method: str, url: str, headers: dict[str, str] | None = None, body: bytes = b"", timeout: float = 10,
                   done: Callable[[bytes], bool] | None = None, most: int = 2 * 1024 * 1024) -> Reply:
    """Like request(), for an address that a person typed. https and port 443 only; the name is looked up
    once, every address it has must be public, and the call goes to the one that was checked. timeout is
    for all of it. done(what came so far) ends the reading: some servers never end their answer."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
        good = (parts.scheme == "https" and host and parts.port in (None, 443) and not parts.fragment
                and parts.username is None and parts.password is None)
    except ValueError:
        good = False
    if not good:
        raise NotPublic("only https addresses on port 443 without a user name can be called")
    until = time.monotonic() + timeout
    try:
        addresses = resolve(host)
    except (OSError, UnicodeError):
        raise Unreachable("no such address") from None
    if not addresses or not all(is_public(a) for a in addresses):
        raise NotPublic("the address is not on the public internet")
    # A Lambda function has no way out over IPv6.
    address = next((a for a in addresses if ":" not in a), addresses[0])
    connection = _Checked(host, address, max(0.1, until - time.monotonic()))
    clock = None
    sent = False
    try:
        connection.connect()
        # A server that sends one byte now and then never runs into the timeout of one read.
        clock = threading.Timer(max(0.1, until - time.monotonic()), _cut, [connection.sock])
        clock.daemon = True
        clock.start()
        connection.sock.do_handshake()
        sent = True
        connection.request(method, (parts.path or "/") + (f"?{parts.query}" if parts.query else ""),
                           body=body or None, headers=headers or {})
        answer = connection.getresponse()
        data = b""
        while not (done and done(data)):
            piece = answer.read1(65536)
            if not piece:
                break
            data += piece
            if len(data) > most:
                raise Unreachable("the answer was too large", True)
        if time.monotonic() >= until:
            raise Unreachable("no answer in time", True)
        return Reply(answer.status, {k.lower(): v for k, v in answer.getheaders()}, data)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise Unreachable("no answer in time" if time.monotonic() >= until else f"no answer ({type(exc).__name__})", sent) from None
    finally:
        if clock:
            clock.cancel()
        connection.close()
