"""Messages about a case: what one says, where it goes, and its links.

A message is a note: a small dict made by note(), stored with the case's change and sent later
by the desk. Notes hold plain text. Each channel escapes it for itself, and links come only from
links_of(case), never from agent or ticket text.
"""

from __future__ import annotations

import logging
import os
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

from botocore.exceptions import BotoCoreError, ClientError

from . import table

LOG = logging.getLogger(__name__)

WORKING, FIXED, NEEDS_YOU, PR_READY, SETTLED, UPDATE, TEST = (
    "working", "fixed", "needs_you", "pr_ready", "settled", "update", "test")
HEADS = {
    WORKING: "We're on it",
    FIXED: "Fixed",
    NEEDS_YOU: "Not fixed yet: you need to act",
    PR_READY: "Fix ready: please check it",
    SETTLED: "Back to normal",
    UPDATE: "Update",
    TEST: "Test message",
}
# The parts of a note in the order people read them, and their headings. Empty parts are left out.
PARTS = (
    ("happened", "What happened"),
    ("found", "What the agent found"),
    ("did", "What we did"),
    ("why", "Why it was not fixed"),
    ("todo", "What you need to do"),
    ("waiting", "What happens next"),
)
LAST_LINE = "Written with an AI agent. Check before you act."
ASKS = {NEEDS_YOU, PR_READY}  # a person has to act: always by e-mail too. Ask asks(note), not this
NOT_STARTED = "not_started"  # a look of its own, see look(); not a kind

SLACK, TEAMS, EMAIL, SERVICENOW, JIRA = "slack", "teams", "email", "servicenow", "jira"
TICKETS = {SERVICENOW, JIRA}  # never a person who was reached
SLACK_DEFAULT, TEAMS_DEFAULT = "slack-default", "teams-default"
NOBODY = "nobody"  # not a channel: nothing is set up, so the desk marks the case and fails its run

REMOVED = "[removed]"
# How a name for a secret is written. PGPASSWORD, dbPassword, MasterUserPassword and client_secret are
# such names, 'bypass' and 'maxTokens' are not.
_START = r"(?<![A-Za-z0-9_-])"
_PASSWORD = (r"(?:passwords?|passwd|passphrase|passcode|pwd|(?<![A-Za-z])pass|(?-i:(?<=[a-z0-9])Pass)|client[_-]?secret|secret[_-]?(?:string|binary)"
             r"|secret[_-]?key[_-]?base|(?:access|account|secret|api|private|encryption|shared|signing)[_-]?(?:access[_-]?)?key)")
_TOKEN = r"(?:secret|token|credentials?|authorization|(?:access|account|secret|api|private|encryption|signing)[ ](?:access[ ])?key)"
_MARKS = r"[\\\"'`*_\])]{0,8}"  # quotes, Markdown and brackets between the name and its : or =
_IS = r"(?:=>|=+(?![=>])|%3[DA])"
_AFTER = r"(?>[*_]*\s*[*_]*)"
_NOTHING = r"(?!(?:\\{0,7}[\"'`])?(?:true|false|null|none|nil)(?![^\s\"'`,;&.)}\]\\]))"  # 'password: null' says something useful
# A quoted value goes as a whole, also when its last quote was cut off.
_QUOTED = r"(?:\\{1,7}\"(?:(?!\\{1,7}\")[^\n])+(?:\\{1,7}\")?|\"(?:\\.|[^\"\\\n])+\"?|'(?:\\.|[^'\\\n])+'?|`[^`\n]+`?)"
_VALUE = r"(?:\[removed\]|\[\s*(?:" + _QUOTED + r"[\s,]*)+\]?|" + _QUOTED + r"|[^\s\"'`,;&]+)"  # one, or a list of them
_ORDINARY_WORD = r"(?![A-Z]?[a-z]+(?:[-.][a-z]*)*(?![A-Za-z0-9+/_~=-]))"  # 'Basic authentication', not 'Basic dXNlcjpw...'
# The address of a secret in Secrets Manager says where it is, not what it is. People need it to give access.
_SECRET_ARN = re.compile(r"(arn:aws[a-z-]*:secretsmanager:[a-z0-9-]*:[^:\s]*:secret:[\w/+=.@!*?-]+(?::[\w-]*){0,3})")
_SECRETS = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)", re.DOTALL), REMOVED),
    (re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b"), REMOVED),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[\w-]{16,}|xox[a-z]-[\w-]{10,}"
                r"|xapp-[\w-]{10,}|sk-[\w-]{20,}|sk_live_\w{16,}|AIza[\w-]{30,}|npm_[A-Za-z0-9]{20,})"), REMOVED),
    (re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?"), REMOVED),
    (re.compile(r"(authorization" + _MARKS + r"\s*(?:[:=]|%3[DA])\s*[\\\"'`]{0,8}(?:Bearer|Basic|Token)\s+)[^\s\"'`,;&\\]+", re.IGNORECASE), r"\1" + REMOVED),
    (re.compile(r"\b((?i:Bearer|Basic))\s+" + _ORDINARY_WORD + r"[A-Za-z0-9+/_.~-]{12,}=*"), r"\1 " + REMOVED),
    # user:password@host in any address, but not host:port/path@x
    (re.compile(r"\b([a-z][a-z0-9+.-]{1,20}://)[^\s/@:]{0,256}:(?!\d{1,5}[/?#])[^\s@]{1,256}(?:@[^\s@/:]{1,256}){0,3}@", re.IGNORECASE), r"\1" + REMOVED + "@"),
    # {"name": "DB_PASSWORD", "value": "..."} as in task definitions and parameters
    (re.compile(r"((?:name|key)" + _MARKS + r"\s*[:=]\s*[\\\"'`]{0,8}[\w.-]{0,60}?(?:" + _PASSWORD + "|" + _TOKEN + ")" + _MARKS
                + r"[\s,]*[\\\"'`]{0,8}\w{0,20}value" + _MARKS + r"\s*[:=]\s*)" + _NOTHING + _VALUE, re.IGNORECASE), r"\1" + REMOVED),
    # <Password>...</Password>
    (re.compile(r"(<[\w.:-]{0,60}?(?:" + _PASSWORD + "|" + _TOKEN + r")(?:\s[^<>]{0,200})?>)[^<]{1,2000}(?=</)", re.IGNORECASE), r"\1" + REMOVED),
    # | DB_PASSWORD | ... | in a Markdown table, but not the heading of the table
    (re.compile(r"((?:^|\|)[ \t]*[*`_]{0,3}[\w.-]{0,60}?(?:" + _PASSWORD + "|" + _TOKEN + r")[*`_]{0,3}[ \t]*\|[ \t]*)"
                r"(?![^\n]*\n[ \t]*\|?[ \t]*:?--)(?=[^|\s])[^|\n]*[^|\s]", re.IGNORECASE | re.MULTILINE), r"\1" + REMOVED),
    # --password ... and --master-user-password ...
    (re.compile(r"((?<![\w-])--(?:\w{1,30}-){0,4}(?:" + _PASSWORD + r"|secret|token)\s+)(?!-)" + _VALUE, re.IGNORECASE), r"\1" + REMOVED),
    # password=..., "db_password": "...", **Password:** ..., AccountKey=..., token=..., client_token: ...
    (re.compile("(" + _START + r"(?:[A-Za-z0-9_-]{0,60}?" + _PASSWORD + _MARKS + r"\s*(?:" + _IS + r"|:=?(?!=))"
                r"|[A-Za-z0-9_-]{0,60}?" + _TOKEN + r"(?:" + _MARKS + r"\s*" + _IS + r"|[\\\"'`*_\]]{1,8}\s*:|:(?=\S))"
                r"|[A-Za-z0-9_-]{1,60}?" + _TOKEN + r"\s*:)" + _AFTER + r")(?![*_\s])" + _NOTHING + _VALUE, re.IGNORECASE), r"\1" + REMOVED),
    # 'token: ...' in a sentence, but not before two ordinary words: 'Invalid token: signature expired' stays
    (re.compile("(" + _START + _TOKEN + r"\s*:\s+)(?!(?-i:[A-Z]?[a-z]{1,19}(?:'[a-z]{1,2})?|\d{1,4})[ \t]+[A-Za-z(])" + _VALUE, re.IGNORECASE), r"\1" + REMOVED),
    # links that are passwords: Teams, Azure and signed AWS links, and incoming webhooks
    (re.compile(r"((?:[?&;](?:sig|signature)|\bX-Amz-Signature)=)[^\s&\"']+", re.IGNORECASE), r"\1" + REMOVED),
    (re.compile(r"((?:\bhooks\.slack(?:-gov)?\.com|\bwebhook\.office\.com)/)[^\s\"'`<>|)]+", re.IGNORECASE), r"\1" + REMOVED),
]


class NotDelivered(Exception):
    """A message did not go out; the text is one plain sentence for the crew room, without
    addresses or secrets. retry_after: seconds the other side asked us to wait (0 = as usual).
    final: trying again cannot help."""

    def __init__(self, message: str, retry_after: int = 0, final: bool = False):
        super().__init__(message)
        self.retry_after, self.final = retry_after, final


class NotYet(Exception):
    """It has to wait so many seconds. Not a failed try."""

    def __init__(self, seconds: int):
        super().__init__(f"not for {seconds} seconds")
        self.seconds = seconds


def redact(text: Any) -> str:
    """The text without what looks like a secret: keys, tokens, passwords, connection strings. It cannot
    know every form ('the password is ...'), and it removes a word too many rather than one too few."""
    parts = _SECRET_ARN.split(str(text or ""))  # every second part is the ARN of a secret
    for n in range(0, len(parts), 2):
        for pattern, instead in _SECRETS:
            parts[n] = pattern.sub(instead, parts[n])
    return "".join(parts)


def clip(text: Any, limit: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "\u2026"


def note(key: str, kind: str, headline: str, *, happened: str = "", found: str = "", did: str = "", why: str = "",
         todo: list[str] | tuple[str, ...] = (), waiting: str = "") -> dict[str, Any]:
    """One message. key: used once per attempt of a case, so the same news is never queued twice."""
    if kind not in HEADS:
        raise ValueError(f"unknown kind {kind!r}")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", key):
        raise ValueError(f"not a note key: {key!r}")
    todo = [todo] if isinstance(todo, str) else todo
    return {
        "key": key, "kind": kind, "headline": clip(redact(headline), 300), "happened": clip(redact(happened), 1200),
        "found": clip(redact(found), 1200), "did": clip(redact(did), 1200), "why": clip(redact(why), 600),
        "todo": [clip(redact(t), 350) for t in todo if str(t or "").strip()][:10], "waiting": clip(redact(waiting), 300),
    }


def asks(note: dict[str, Any]) -> bool:
    """Does a person have to act? Then they are mentioned and get an e-mail too. Findings that come after
    the hand-over (cases.hand_over, late) are an UPDATE, but with steps in it they are the real answer."""
    return note["kind"] in ASKS or (
        note["kind"] == UPDATE and bool(note.get("todo")) and str(note.get("key") or "").startswith(("findings-", "update-")))


def look(note: dict[str, Any]) -> str:
    """The kind whose colour and icon a channel shows, or NOT_STARTED."""
    if note["kind"] == WORKING and note.get("key") == "start-delayed":
        return NOT_STARTED
    return NEEDS_YOU if note["kind"] == UPDATE and asks(note) else note["kind"]


def heading(note: dict[str, Any]) -> str:
    """The first words of the message. Mostly HEADS[kind]."""
    if look(note) == NOT_STARTED:
        return "Not started yet"
    return "Update: you need to act" if note["kind"] == UPDATE and asks(note) else HEADS[note["kind"]]


def _crew_link(case: dict[str, Any]) -> list[tuple[str, str]]:
    """The case in the crew room, or the crew room for a message about no case. CREW_URL is its address;
    without one there is no link."""
    url = os.environ.get("CREW_URL", "").strip()
    if not re.fullmatch(r"https://[^\s<>|\"#?]+", url):
        return []
    url = url.rstrip("/") + "/"
    if not case.get("sk"):
        return [("Open the crew room", url)]
    return [("Open in the crew room", f"{url}#cases/{quote(case['sk'], safe='')}")]


def links_of(case: dict[str, Any], note: dict[str, Any] | None = None) -> list[tuple[str, str]]:
    """(label, address), the one people need first: the crew room, then the fix. With a note that asks
    to check the fix, the fix comes first. Only https addresses our own code stored on the case."""
    links, number = case.get("links") or {}, (case.get("ticket") or {}).get("number") or ""
    named = (("pr", "Pull request"), ("investigation", "Investigation"), ("ticket", f"ServiceNow {number}".strip()),
             ("repo", "Repository"), ("alarm", "Alarm"))
    found = [(label, links[key]) for key, label in named if re.fullmatch(r"https://[^\s<>|\"]+", str(links.get(key) or ""))]
    jira = case.get("jira") or {}
    if re.fullmatch(r"https://[^\s<>|\"]+", str(jira.get("url") or "")):
        found.append((f"Jira {jira['key']}", jira["url"]))
    first = 1 if note and note["kind"] == PR_READY and found and found[0][0] == "Pull request" else 0
    return found[:first] + _crew_link(case) + found[first:]


def _channels(row: dict[str, Any], slack: str, teams: str) -> list[str]:
    return ([slack] if row.get("slackChannel") else []) + ([teams] if row.get("teamsLabel") else [])


def default_targets() -> list[str]:
    """The default channels; without any, e-mail; without that, []. For a channel that keeps failing."""
    found = _channels(table.db().get("SETTING", "notify") or {}, SLACK_DEFAULT, TEAMS_DEFAULT)
    return found or ([EMAIL] if os.environ.get("ALERT_EMAILS_SET") == "true" else [])


def targets(case: dict[str, Any], note: dict[str, Any]) -> list[str]:
    """Every place this note goes, each its own job: all channels of the project, or else the default
    channels; e-mail as well when a person has to act, or when there is no channel at all; and the
    ticket. No person among them = nobody hears it, whatever the ticket gets."""
    settings = table.db().get("SETTING", "notify") or {}
    repo = (table.db().get("REPO", case["repo"]) or {}) if case.get("repo") else {}
    found = _channels(repo, SLACK, TEAMS) or _channels(settings, SLACK_DEFAULT, TEAMS_DEFAULT)
    always = settings.get("alwaysEmail") is not False
    if os.environ.get("ALERT_EMAILS_SET") == "true" and (not found or (always and asks(note))):
        found.append(EMAIL)
    found = found or [NOBODY]
    if case.get("ticket") and os.environ.get("SERVICENOW_MODE") == "notes":
        found.append(SERVICENOW)
    if _wants_jira(case, note, repo):
        found.append(JIRA)
    return found


def _wants_jira(case: dict[str, Any], note: dict[str, Any], repo: dict[str, Any]) -> bool:
    """A Jira ticket is made when a person has to act, and hears everything from then on. A joined case has
    none of its own: what is said about it goes to the ticket of the case it follows, if there is one."""
    if not (repo.get("jira") or {}).get("projectKey") or case.get("test") or case.get("jiraGone"):
        return False
    has = (case.get("jira") or {}).get("key")
    if not has and case.get("joinedTo"):
        has = ((table.db().get("CASE", case["joinedTo"]) or {}).get("jira") or {}).get("key")
        if not has:
            return False
    return bool(has or asks(note)) and bool((table.db().get("SETTING", "jira") or {}).get("site"))


# --- one message, the same in every channel ----------------------------------------------------

FULL = 1200
# How long 'What the agent found' and every other part may be in chat: the first pair that fits is
# used. An e-mail uses the first pair. A person reads this on a phone at night; the crew room has the full text.
CUTS = ((600, FULL), (200, 600), (60, 60))


def one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


def _plain(text: str) -> str:
    """Agents write Markdown. Without its headings and bold marks it reads well everywhere."""
    text = re.sub(r"(?m)^[ \t]*#{1,6}[ \t]+", "", text)
    return re.sub(r"(?<![\w/*])\*\*(?=[^\s*])([^\n]*?[^\s*])\*\*(?![\w/*])", r"\1", text)


def fit(text: str, limit: int, escape: Callable[[str], str]) -> str:
    """The escaped text in at most limit characters, never cut inside an escaped character."""
    text = clip(text, limit)
    while len(escape(text)) > limit:
        text = clip(text, len(text) - max(1, (len(escape(text)) - limit) // 5))
    return escape(text)


def _when(case: dict[str, Any]) -> str:
    """'23 Dec 2026, 03:00 UTC': a case id starts with the time of the alarm or the ticket."""
    try:
        start = datetime.strptime(str(case.get("sk") or "")[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return ""
    return f"{start.day} {start:%b %Y, %H:%M} UTC"


def about(case: dict[str, Any]) -> str:
    """Which project, what (with the number of alarms joined to it), and since when, in one line. '' for a message about no case."""
    title, when, count = one_line(case.get("title")), _when(case), case.get("firedCount") or 1
    more = len({c for c in case.get("followers") or () if "-a-" in c} - set(case.get("earlier") or ()))
    if case.get("source") == "ticket":
        title, when = f"Ticket {title}", when and f"opened {when}"
    elif title:
        title, when = f"Alarm {title}" + (f" and {more} more" if more else ""), when and (f"went off {count} times since {when}" if count > 1 else f"went off {when}")
    return " | ".join(t for t in (case.get("repo"), title, when if title else "") if t)


def sections(case: dict[str, Any], note: dict[str, Any], found: int = FULL, rest: int = FULL) -> list[tuple[str, str, Any]]:
    """(part, heading, text) in reading order; the text of 'todo' is a list when there are steps.
    It says so when there is nothing to do: that is what a person who was woken wants to know. When
    they have to act, the steps come right after what happened, before the longer explanations."""
    out: list[tuple[str, str, Any]] = []
    order = sorted(PARTS, key=lambda p: ("happened", "todo").index(p[0]) if p[0] in ("happened", "todo") else 2) if asks(note) else PARTS
    for part, title in order:
        value: Any = note.get(part) or ""
        if part == "todo":
            # Agents often number their steps; every channel does that itself.
            value = [re.sub(r"^(?:\d{1,2}[.)]|[-*\u2022])\s+", "", one_line(_plain(step))) for step in value]
            if not value and asks(note):
                value = ["Look at it and decide what to do."]
            if not value and look(note) == NOT_STARTED:
                value = "If this is urgent, look at it yourself now."
            value = value or {WORKING: "Nothing yet.", FIXED: "Nothing.", SETTLED: "Nothing."}.get(note["kind"], "")
        elif value:
            value = clip(_plain(value), found if part == "found" else rest)
            if part == "found" and value.endswith("\u2026") and case.get("found"):
                value += " (The crew room has the full text.)"
        if value:
            out.append((part, title, value))
    return out


def headline(case: dict[str, Any], note: dict[str, Any]) -> str:
    """One line. An address that is among the links anyway is left out: it would not be readable, and
    bold marks next to it break it."""
    text = one_line(note["headline"])
    for _, url in links_of(case):
        if text.endswith(url):
            text = text[:-len(url)].rstrip(": ") + "."
    return text


def summary(case: dict[str, Any], note: dict[str, Any], otherwise: str) -> str:
    """One line for an inbox or a notification. When a person has to act it names the alarm or the
    ticket, so two cases of one night do not look the same. Every other message: otherwise."""
    if asks(note) and case.get("title"):
        what = "Fix ready to check" if note["kind"] == PR_READY else "You need to act"
        return one_line(f"{what}: {case['title']}" + (f" ({case['repo']})" if case.get("repo") else ""))
    return one_line(otherwise)


def last_line(note: dict[str, Any]) -> str:
    return " ".join(t for t in (note.get("sentHere"), LAST_LINE) if t)


def _email(case: dict[str, Any], note: dict[str, Any]) -> tuple[str, str]:
    """(subject, text). SNS takes at most 99 ASCII characters on one line as a subject."""
    subject = summary(case, note, f"{heading(note)} - {case['repo'] + ': ' if case.get('repo') else ''}{headline(case, note)}")
    subject = unicodedata.normalize("NFKD", subject.replace("\u2019", "'")).encode("ascii", "ignore").decode()
    subject = one_line("".join(c for c in subject if c.isprintable()))
    blocks = ["\n".join(t for t in (heading(note), headline(case, note), about(case)) if t)]
    for _, title, value in sections(case, note, found=CUTS[0][0]):
        if isinstance(value, list):
            value = "\n".join(f"{n}. {step}" for n, step in enumerate(value, 1))
        blocks.append(f"{title}:\n{value}")
    links = links_of(case, note)
    if links:
        blocks.append("Links:\n" + "\n".join(f"{label}: {url}" for label, url in links))
    return subject if len(subject) <= 99 else subject[:96].rstrip() + "...", "\n\n".join([*blocks, last_line(note)])


# --- sending ------------------------------------------------------------------------------------

def send(case: dict[str, Any], note: dict[str, Any], target: str) -> None:
    """Send one note to one target. Called only by the desk, for one claimed 'say' job.

    case    the case as it is now, or {} for a message about no case (the daily limit): then there
            is no project, no thread and no link but the one to the crew room.
    target  slack, teams                    the project's channel: REPO/<case.repo> slackChannel and
                                            slackMention, or the Teams link in the secret
                                            teams.secret_name(prefix, repo)
            slack-default, teams-default    the same from SETTING/notify; the secret's key is 'default'
            email                           plain text to ALERTS_TOPIC_ARN, subject at most 99 characters
            (servicenow and jira go to write(case, note) of their modules, nobody goes nowhere)

    Returns None when the other side accepted it. Raises NotDelivered for everything else, with a
    sentence that holds no address: a channel that was removed since, a refusal, a time-out.
    It never retries by itself, never picks another target and never writes to the table.
    Show heading(note), the headline, PARTS that are not empty, links_of(case, note) and LAST_LINE.
    Mention a person only when asks(note).
    """
    ways = {SLACK: _to_slack, SLACK_DEFAULT: _to_slack, TEAMS: _to_teams, TEAMS_DEFAULT: _to_teams, EMAIL: _to_email}
    if target not in ways:
        raise ValueError(f"send() does not send to {target!r}")
    try:
        ways[target](case or {}, note, target)
    except NotDelivered:
        raise
    except (ClientError, BotoCoreError) as exc:
        code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else type(exc).__name__
        LOG.warning("AWS refused or missed a message to %s: %s", target, code)
        if target == EMAIL and code == "NotFound":
            raise NotDelivered("The AWS topic for alert e-mails does not exist.") from None
        if code in ("NotFound", "NotFoundException", "ResourceNotFoundException", "InvalidRequestException"):
            raise NotDelivered("This channel is not set up in AWS any more. Save it again in the crew room.") from None
        if code in ("AuthorizationError", "AccessDenied", "AccessDeniedException"):
            raise NotDelivered("AWS does not allow the agent to send to this channel.") from None
        raise NotDelivered("AWS did not accept the message.") from None
    except Exception as exc:  # noqa: BLE001 - one message must not stop the others; the text could hold the address
        LOG.error("could not send to %s: %s", target, type(exc).__name__)
        raise NotDelivered("The message could not be sent because of a fault in our own code or settings.") from None


def _place_of(case: dict[str, Any], note: dict[str, Any], default: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    """The row that names the channel, and the note. A project with a channel of its own only gets
    here with the default one when its own failed: then the note says so."""
    repo = str(case.get("repo") or "")
    row = (table.db().get("REPO", repo) or {}) if repo else {}
    if not default:
        return row, note
    if row.get("slackChannel") or row.get("teamsLabel"):
        note = {**note, "sentHere": f"You read this here because we could not reach a channel of {repo}."}
    return table.db().get("SETTING", "notify") or {}, note


def _to_slack(case: dict[str, Any], note: dict[str, Any], target: str) -> None:
    from . import slack  # slack.py uses this module
    row, note = _place_of(case, note, target == SLACK_DEFAULT)
    channel, mention = str(row.get("slackChannel") or ""), str(row.get("slackMention") or "")
    if not slack.CHANNEL_ID.match(channel):
        raise NotDelivered("There is no Slack channel here any more.")
    slack.publish(channel, slack.render(note, case, mention if slack.USER_ID.match(mention) else ""))


def _to_teams(case: dict[str, Any], note: dict[str, Any], target: str) -> None:
    from . import slack, teams
    default = target == TEAMS_DEFAULT
    row, note = _place_of(case, note, default)
    if not row.get("teamsLabel"):
        raise NotDelivered("There is no Teams channel here any more.")
    name = teams.secret_name(os.environ["NAME_PREFIX"], "default" if default else case["repo"])
    url = slack.client("secretsmanager").get_secret_value(SecretId=name).get("SecretString") or ""
    teams.post(url.strip(), teams.card(note, case))


def _to_email(case: dict[str, Any], note: dict[str, Any], target: str) -> None:
    from . import slack
    topic = os.environ.get("ALERTS_TOPIC_ARN", "")
    if not topic:
        raise NotDelivered("No alert e-mail is set up.")
    subject, text = _email(case, note)
    slack.client("sns").publish(TopicArn=topic, Subject=subject, Message=text)
