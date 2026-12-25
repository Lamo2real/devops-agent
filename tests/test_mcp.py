"""The client that asks a tool server for its tools, and the calls to an address that a person typed."""

import json
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time

import pytest

from devops_agent_lambdas import mcp, outbound
from fake_tools import DOCS, ToolServers, tool

URL = "https://docs.example.com/mcp"
KEY = {"Authorization": "Bearer read-key"}


@pytest.fixture
def servers():
    return ToolServers()


def look(servers, url=URL, headers=KEY):
    return mcp.look(url, headers, request=servers.request)


# --- reading the tools -------------------------------------------------------------------------

def test_only_tools_that_say_they_read_are_offered_and_the_rest_are_counted(servers):
    found = look(servers)
    assert found.tools == [{"name": "search_pages", "title": "Search the pages"}, {"name": "read_page", "title": "Read a page"},
                           {"name": "list_spaces", "title": "List the spaces"}]
    assert found.left_out == 4 and found.server == "docs"  # writes, deletes, says nothing, says both


@pytest.mark.parametrize("marks", [None, [], "readOnlyHint", {}, {"readOnlyHint": "true"}, {"readOnlyHint": 1}, {"readOnlyHint": False},
                                   {"readOnlyHint": True, "destructiveHint": True}, {"destructiveHint": False}])
def test_anything_but_a_clear_mark_is_a_no(marks):
    assert not mcp.only_reads({"name": "x", "annotations": marks})


def test_a_name_aws_cannot_take_or_that_comes_twice_is_left_out(servers):
    servers.tools["docs.example.com"] = [tool("a.b", readOnlyHint=True), tool("x" * 129, readOnlyHint=True), {"name": 7}, "odd",
                                         tool("same", readOnlyHint=True), tool("same", destructiveHint=True), tool("good", readOnlyHint=True)]
    found = look(servers)
    assert [t["name"] for t in found.tools] == ["good"] and found.left_out == 6 and found.bad_names == 2


def test_aws_ops_agent_takes_names_of_up_to_64_characters(servers):
    servers.tools["docs.example.com"] = [tool("x" * 64, readOnlyHint=True), tool("y" * 65, readOnlyHint=True), tool("z" * 65)]
    found = look(servers)
    assert [t["name"] for t in found.tools] == ["x" * 64] and (found.left_out, found.bad_names) == (2, 1)


def test_the_session_and_the_agreed_version_go_with_every_later_call_and_the_key_with_all(servers):
    look(servers)
    (_, first, hello), (_, second, ready), *lists = servers.calls
    assert [m["method"] for m in (hello, ready)] == ["initialize", "notifications/initialized"] and "id" not in ready
    assert [m[2]["params"] for m in lists] == [{}, {"cursor": "5"}]
    assert "Mcp-Session-Id" not in first and second["Mcp-Session-Id"] == lists[1][1]["Mcp-Session-Id"] == "s-1"
    assert second["MCP-Protocol-Version"] == "2025-06-18"
    assert all(h["Authorization"] == "Bearer read-key" and "text/event-stream" in h["Accept"] for _, h, _ in servers.calls)


def test_an_answer_as_events_is_read(servers):
    assert len(look(servers, "https://metrics.example.com/mcp").tools) == 2


def test_the_reading_stops_at_our_answer_and_skips_what_is_not_ours():
    events = mcp._Events(2)
    other = b'event: message\r\ndata: {"jsonrpc":"2.0","method":"notifications/message"}\r\n\r\ndata: {"id":1,"result":{}}\r\n\r\n'
    assert not events(other)
    assert not events(other + b': keep-alive\n\ndata: {"id":2,\ndata: "result":')
    assert events(other + b': keep-alive\n\ndata: {"id":2,\ndata: "result":{"ok":1}}\n\nmore that never ends')
    assert events.found["result"] == {"ok": 1}


@pytest.mark.parametrize("mark", ["\u2028", "\u2029", "\x85"])
def test_a_line_mark_inside_a_text_does_not_break_an_event(mark):
    message = {"id": 1, "result": {"tools": [{"name": "x", "description": f"one{mark}two"}]}}
    events = mcp._Events(1)
    assert events(b"data: " + json.dumps(message, ensure_ascii=False).encode() + b"\n\n") and events.found == message
    head, tail = json.dumps(message, ensure_ascii=False).split(', "result"')
    events = mcp._Events(1)
    assert events(f'event: message\r\ndata: {head},\r\ndata: "result"{tail}\r\n\r\n'.encode()) and events.found == message


@pytest.mark.parametrize("count,per_page", [(201, 100), (22, 2)])
def test_too_many_tools_or_pages_are_refused(servers, count, per_page):
    servers.tools["docs.example.com"] = [tool(f"t{i}", readOnlyHint=True) for i in range(count)]
    servers.per_page = per_page
    with pytest.raises(mcp.McpError, match="too many tools"):
        look(servers)


@pytest.mark.parametrize("reply,words", [
    (outbound.Reply(401), "did not accept this key"), (outbound.Reply(403), "did not accept this key"),
    (outbound.Reply(401, {"www-authenticate": 'Bearer resource_metadata="https://x"'}), "sign-in window"),
    (outbound.Reply(302, {"location": "https://elsewhere.example.com"}), "sends us on"), (outbound.Reply(404), "no tool server"),
    (outbound.Reply(400), "not like a tool server"), (outbound.Reply(500), "did not answer"),
    (outbound.Reply(200, {}, b"<html>"), "not like a tool server"), (outbound.Reply(200, {}, b"[]"), "not like a tool server"),
    (outbound.Reply(200, {}, b'{"id":1,"error":{"code":1,"message":"secret stuff"}}'), "not like a tool server"),
    (outbound.Reply(200, {}, b'{"id":1,"result":{"protocolVersion":"x\\r\\nEvil: 1"}}'), "not like a tool server"),
    (outbound.Unreachable("no answer"), "did not answer"), (outbound.NotPublic("no"), "public internet"),
])
def test_every_other_answer_is_said_in_plain_words(reply, words):
    def request(*args, **kw):
        if isinstance(reply, Exception):
            raise reply
        return reply
    with pytest.raises(mcp.McpError, match=words) as said:
        mcp.look(URL, KEY, request=request)
    assert "read-key" not in str(said.value) and "example.com" not in str(said.value) and "secret stuff" not in str(said.value)


def test_all_calls_together_have_one_limit_of_time(monkeypatch, servers):
    now, given = [100.0], []
    monkeypatch.setattr(mcp.time, "monotonic", lambda: now[0])

    def slow(*args, timeout, **kw):
        given.append(timeout)
        now[0] += 4
        return servers.request(*args, timeout=timeout, **kw)
    with pytest.raises(mcp.McpError, match="in time"):
        mcp.look(URL, KEY, request=slow)
    assert given == [10, 6, 2]


# --- addresses that a person typed ---------------------------------------------------------------

@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "240.0.0.1", "255.255.255.255",
    "::1", "::", "fe80::1", "fe80::1%en0", "fd00:ec2::254", "fec0::1", "ff02::1", "::ffff:10.0.0.1", "::ffff:169.254.169.254", "::127.0.0.1",
    "64:ff9b::a9fe:a9fe", "2002:7f00:1::", "2001:db8::1", "198.51.100.1", "nonsense"])
def test_addresses_that_are_not_public(address):
    assert not outbound.is_public(address)


@pytest.mark.parametrize("address", ["93.184.216.34", "2606:4700::1111", "::ffff:93.184.216.34"])
def test_addresses_that_are_public(address):
    assert outbound.is_public(address)


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kw):
        raise AssertionError("nothing may be called")
    monkeypatch.setattr(outbound.socket, "create_connection", refuse)


@pytest.mark.parametrize("url", ["http://docs.example.com/", "https://docs.example.com:8443/", "https://user:pw@docs.example.com/", "https:///x",
                                 "https://docs.example.com/#x", "ftp://docs.example.com", "https://[::1", "https://docs.example.com:x/"])
def test_only_plain_https_on_its_own_port_is_called(no_network, url):
    with pytest.raises(outbound.NotPublic):
        outbound.public_request("POST", url)


@pytest.mark.parametrize("found", [["10.0.0.1"], ["93.184.216.34", "127.0.0.1"], []])
def test_one_address_that_is_not_public_is_enough_to_refuse(monkeypatch, no_network, found):
    monkeypatch.setattr(outbound, "resolve", lambda host: found)
    with pytest.raises(outbound.NotPublic):
        outbound.public_request("POST", URL)


@pytest.mark.parametrize("host", ["127.0.0.1", "0x7f.1", "2130706433", "localhost"])
def test_other_ways_to_write_this_machine_are_refused(no_network, host):
    with pytest.raises((outbound.NotPublic, outbound.Unreachable)):
        outbound.public_request("POST", f"https://{host}/")


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A real TLS server with a certificate for docs.example.com. It sends server.says and, with
    server.stays, leaves the line open. server.asked: which address was called."""
    if not shutil.which("openssl"):
        pytest.skip("no openssl")
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    (tmp_path / "x.cnf").write_text("[req]\ndistinguished_name=d\nx509_extensions=v\nprompt=no\n[d]\nCN=docs.example.com\n"
                                    "[v]\nsubjectAltName=DNS:docs.example.com\nbasicConstraints=critical,CA:TRUE\n")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(cert), "-days", "2",
                    "-config", str(tmp_path / "x.cnf")], check=True, capture_output=True)
    inside = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    inside.load_cert_chain(cert, key)
    listener = socket.create_server(("127.0.0.1", 0))
    real = socket.create_connection
    monkeypatch.setattr(ssl, "_create_default_https_context", lambda: ssl.create_default_context(cafile=str(cert)))

    class Server:
        says, stays, drip, asked, lookups, got = [], False, False, [], [], b""
        names = ["93.184.216.34"]
        over = threading.Event()

    def whole(line):
        """The request with its body: closing a line with something unread on it resets it."""
        got = b""
        while part := line.recv(65536):
            got += part
            head, end, body = got.partition(b"\r\n\r\n")
            size = re.search(rb"(?i)\r\nContent-Length: (\d+)", head)
            if end and len(body) >= int(size[1] if size else 0):
                break
        return got

    def run():
        while True:
            try:
                plain, _ = listener.accept()
            except OSError:
                return
            try:
                with inside.wrap_socket(plain, server_side=True) as line:
                    Server.got = whole(line)
                    for part in Server.says:
                        line.sendall(part)
                    while Server.drip and not Server.over.wait(0.05):
                        line.sendall(b"x")
                    if Server.stays:
                        Server.over.wait(20)
            except OSError:
                pass

    def connect(address, timeout=None):
        Server.asked.append(address)
        return real(listener.getsockname(), timeout)

    def resolve(host):
        Server.lookups.append(host)
        return Server.names
    monkeypatch.setattr(outbound.socket, "create_connection", connect)
    monkeypatch.setattr(outbound, "resolve", resolve)
    threading.Thread(target=run, daemon=True).start()
    yield Server
    Server.over.set()
    listener.close()


def test_the_call_goes_to_the_checked_address_and_tls_proves_the_name(server):
    server.says = [b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nX-One: a\r\n\r\nhi"]
    reply = outbound.public_request("POST", URL + "?a=1", {"X-Key": "k"}, b"body", timeout=5)
    assert (reply.status, reply.body, reply.headers["x-one"]) == (200, b"hi", "a")
    assert server.asked == [("93.184.216.34", 443)] and server.lookups == ["docs.example.com"]
    assert server.got.startswith(b"POST /mcp?a=1 HTTP/1.1\r\nHost: docs.example.com\r\n") and b"X-Key: k" in server.got
    assert server.got.endswith(b"\r\n\r\nbody")


def test_a_certificate_for_another_name_is_refused(server):
    with pytest.raises(outbound.Unreachable):
        outbound.public_request("POST", "https://other.example.com/", timeout=5)


def test_ipv4_is_taken_first_because_lambda_has_no_ipv6(server):
    server.names, server.says = ["2606:4700::1111", "93.184.216.34"], [b"HTTP/1.1 204 No Content\r\n\r\n"]
    assert outbound.public_request("POST", URL, timeout=5).status == 204 and server.asked == [("93.184.216.34", 443)]


def test_a_redirect_is_an_answer_and_not_followed(server):
    server.says = [b"HTTP/1.1 302 Found\r\nLocation: https://10.0.0.1/\r\nContent-Length: 0\r\n\r\n"]
    assert outbound.public_request("POST", URL, timeout=5).status == 302 and len(server.asked) == 1


def test_a_server_that_never_ends_its_answer_is_left_once_it_has_said_enough(server):
    event = b'data: {"id":1,"result":{}}\n\n'
    server.says, server.stays = [b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n",
                                 b"%x\r\n%s\r\n" % (len(event), event)], True
    started = time.monotonic()
    assert outbound.public_request("POST", URL, timeout=10, done=mcp._Events(1)).body == event
    assert time.monotonic() - started < 8


@pytest.mark.parametrize("says", [[b"HTTP/1.1 200 OK\r\n\r\n"], [b"HTTP/1.1 200 OK\r\nX-Slow: "]])
def test_a_server_that_drips_is_cut_off_in_time(server, says):
    server.says, server.drip = says, True
    started = time.monotonic()
    with pytest.raises(outbound.Unreachable, match="in time"):
        outbound.public_request("POST", URL, timeout=1)
    assert time.monotonic() - started < 6


def test_an_answer_that_is_too_large_is_refused(server):
    server.says = [b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 5000]
    with pytest.raises(outbound.Unreachable, match="too large"):
        outbound.public_request("POST", URL, timeout=5, most=1000)


def test_the_samples_are_what_a_server_sends():
    assert json.loads(json.dumps(DOCS)) == DOCS and all("inputSchema" in t for t in DOCS)
