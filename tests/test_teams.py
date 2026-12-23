"""teams.py: the Adaptive Card, which links are accepted, and what each answer means."""

import json

import pytest

from devops_agent_lambdas import notify, outbound, teams

LINK = "https://default0123.09.environment.api.powerplatform.com/powerautomate/automations/direct/workflows/abc?sig=TOPSECRET"
CASE = {"sk": "20261223T030000Z-a-0123456789ab", "source": "alarm", "title": "orders-disk", "repo": "orders-service",
        "firedCount": 1, "found": "x", "links": {"alarm": "https://alarm.example/1", "pr": "https://github.com/acme/orders/pull/7"}}


def content(note, case=CASE):
    return teams.card(note, case)["attachments"][0]["content"]


def test_the_whole_card():
    note = notify.note("hand-over", notify.NEEDS_YOU, "The disk is almost full.", happened="disk_used_percent is 91.\nIt was 80.",
                       todo=["Delete old logs.", "Turn on log rotation."])
    assert teams.card(note, CASE) == {"type": "message", "attachments": [{
        "contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.2",
            "msteams": {"width": "Full"},
            "body": [
                {"type": "TextBlock", "text": "Not fixed yet: you need to act", "wrap": True, "size": "Large", "weight": "Bolder", "color": "Attention"},
                {"type": "TextBlock", "text": "The disk is almost full.", "wrap": True, "weight": "Bolder", "spacing": "Small"},
                {"type": "TextBlock", "text": "orders-service | Alarm orders-disk | went off 23 Dec 2026, 03:00 UTC", "wrap": True,
                 "isSubtle": True, "spacing": "Small"},
                {"type": "TextBlock", "text": "What happened", "wrap": True, "weight": "Bolder", "spacing": "Medium"},
                {"type": "TextBlock", "text": "disk_used_percent is 91.\n\nIt was 80.", "wrap": True, "spacing": "Small"},
                {"type": "TextBlock", "text": "What you need to do", "wrap": True, "weight": "Bolder", "spacing": "Medium"},
                {"type": "TextBlock", "text": "1. Delete old logs.\r2. Turn on log rotation.", "wrap": True, "spacing": "Small"},
                {"type": "TextBlock", "text": "Written with an AI agent. Check before you act.", "wrap": True, "isSubtle": True,
                 "size": "Small", "spacing": "Medium"},
            ],
            "actions": [{"type": "Action.OpenUrl", "title": "Pull request", "url": "https://github.com/acme/orders/pull/7"},
                        {"type": "Action.OpenUrl", "title": "Alarm", "url": "https://alarm.example/1"}]}}]}


@pytest.mark.parametrize("kind", list(notify.HEADS))
def test_every_kind_has_its_head_and_no_empty_parts(kind):
    card = content(notify.note("k", kind, "Something."), {})
    assert card["body"][0]["text"] == notify.HEADS[kind]
    assert all(block["text"] for block in card["body"]) and "actions" not in card


def test_text_of_others_stays_text():
    evil = "[x](http://evil.example) **a** *b* `c` _d_ ~~e~~ <http://evil.example> disk_used_percent C:\\*"
    note = notify.note("k", notify.NEEDS_YOU, evil, found="[y](http://evil.example)", todo=[evil])
    card = content(note, {**CASE, "title": evil, "links": {"pr": "javascript:alert(1)", "alarm": "http://evil.example"}})
    assert "actions" not in card
    assert teams.escape(evil) == ("\\[x\\](http://evil.example) \\*\\*a\\*\\* \\*b\\* c \\_d\\_ \\~~e\\~~ "
                                  "\\<http://evil.example> disk_used_percent C:\\\\\\*")
    for block in card["body"]:
        assert not block["text"].replace("\\[", "").count("[")


@pytest.mark.parametrize("char", ["x", "*", "\U0001f525", "\u6771"])
def test_a_card_is_never_too_large(char):
    note = notify.note("k", notify.NEEDS_YOU, char * 400, happened=char * 2000, found=char * 2000, did=char * 2000, why=char * 900,
                       todo=[char * 500] * 12, waiting=char * 400)
    card = teams.card(note, {**CASE, "title": char * 400})
    assert len(json.dumps(card, ensure_ascii=False).encode()) <= teams.MAX_BYTES
    texts = [b["text"] for b in card["attachments"][0]["content"]["body"]]
    assert "What you need to do" in texts and texts[-1] == notify.LAST_LINE


@pytest.mark.parametrize("url", [LINK, LINK.replace(".com/", ".com:443/"), LINK.replace("default", "DEFAULT")])
def test_links_that_are_fine(url):
    assert teams.check_url(url) == ""


@pytest.mark.parametrize("url, says", [
    ("", "https://"), (None, "https://"), ("not a link", "without spaces"), (LINK.replace("https", "http"), "https://"),
    ("https://api.powerplatform.com.evil.example/TOPSECRET", "api.powerplatform.com.evil.example"),
    ("https://evilapi.powerplatform.com/TOPSECRET", "evilapi.powerplatform.com"),
    ("https://.api.powerplatform.com/TOPSECRET", "not one of Microsoft Teams"),
    ("https://a.api.powerplatform.com@evil.example/TOPSECRET", "user name"),
    ("https://me:TOPSECRET@a.api.powerplatform.com/", "user name"),
    ("https://evil.example\\@a.api.powerplatform.com/TOPSECRET", "complete link"),
    ("https://a.api.powerplatform.com:8443/TOPSECRET", "port"), ("https://a.api.powerplatform.com:x/TOPSECRET", "complete link"),
    (LINK + "\n", "without spaces"), ("https://a.api.powerplatform\u3002com/TOPSECRET", "without spaces"), ("https://[TOPSECRET", "complete link"),
    ("https://prod-1.westeurope.logic.azure.com:443/workflows/TOPSECRET", "old Teams link"),
    ("https://acme.webhook.office.com/TOPSECRET", "old Teams link")])
def test_links_that_are_refused(url, says):
    reason = teams.check_url(url)
    assert says in reason and "TOPSECRET" not in reason
    with pytest.raises(notify.NotDelivered):
        teams.post(url, {}, lambda *a: pytest.fail("called"))


def test_secret_name():
    assert teams.secret_name("acme", "default") == "acme-crew-teams-37a8eec1ce19687d"
    assert teams.secret_name("acme", "default") != teams.secret_name("acme", "orders-service")


@pytest.mark.parametrize("status", [200, 202])
def test_post_sends_the_card_once(status):
    calls = []
    assert teams.post(LINK, {"a": "\u00e9"}, lambda *a: calls.append(a) or outbound.Reply(status)) is None
    assert calls == [("POST", LINK, {"Content-Type": "application/json"}, '{"a": "\u00e9"}'.encode())]


@pytest.mark.parametrize("status, headers, wait, says", [
    (429, {"retry-after": "120"}, 120, "busy"), (429, {}, 0, "busy"), (503, {"retry-after": "Wed, 23 Dec 2026 03:00:00 GMT"}, 0, "busy"),
    (429, {"retry-after": "99999999"}, 3600, "busy"), (429, {"retry-after": "-5"}, 0, "busy"),
    (400, {}, 0, "make a new link"), (404, {}, 0, "make a new link"), (302, {"location": LINK}, 0, "make a new link")])
def test_what_an_answer_means(status, headers, wait, says):
    calls = []
    with pytest.raises(notify.NotDelivered, match=says) as exc:
        teams.post(LINK, {}, lambda *a: calls.append(a) or outbound.Reply(status, headers))
    assert exc.value.retry_after == wait and len(calls) == 1 and "powerplatform" not in str(exc.value)


def test_no_answer():
    def request(*a):
        raise outbound.Unreachable("no answer", True)
    with pytest.raises(notify.NotDelivered, match="did not answer"):
        teams.post(LINK, {}, request)
