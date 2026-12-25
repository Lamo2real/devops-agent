"""The channels a team connected (Slack, Microsoft Teams), and who uses which.

    CHANNEL/<id>        one channel: {kind, name, slackChannel, teamId, confirmedAt, setAt, testedAt, addedAt,
                        addedBy, lastOkAt, problem, problemAt}. setAt and testedAt are milliseconds, so that an
                        answer to an older test never counts; every other time is seconds.
                        id: slack-<channel id>, or teams-<the end of the name of the secret with its link>
    CHANNEL-GONE/<id>   the name of a channel that was removed, for 30 days: messages may still wait for it
    REPO/<name>         channels: [id], mentions: {id: Slack user}: a project's own
    SETTING/notify      the same, for everything without a channel of its own

Before there could be many, a row named one Slack channel and one Teams channel itself (slackChannel,
slackMention, teamsLabel, channelsConfirmedAt, channelsSetAt). Such a row is read as a list until the first
change of its channels; adopt() makes the CHANNEL rows it needs.

This module only reads, adopts, and notes how a message went. What people change is in crew/channel_routes.py.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from . import table

SLACK, TEAMS = "slack", "teams"
ID = re.compile(r"slack-[CG][A-Z0-9]{8,12}|teams-[0-9a-f]{16}")
OLD_FIELDS = ("slackChannel", "slackLabel", "slackMention", "teamsLabel", "channelsConfirmedAt", "channelsSetAt")
KEEP_GONE = 30 * 24 * 3600

Row = dict[str, Any]


def slack_id(channel: str) -> str:
    return f"{SLACK}-{channel}"


def teams_id(key: str) -> str:
    """The id of the one Teams channel a project (or 'default') had: teams.secret_name() ends the same way."""
    return f"{TEAMS}-{hashlib.sha256(key.encode()).hexdigest()[:16]}"


def secret_name(prefix: str, channel_id: str) -> str:
    return f"{prefix}-crew-{channel_id}"  # <prefix>-crew-teams-<16 hex>


def is_old(row: Row) -> bool:
    """Its channels are still in the fields from before the lists."""
    return "channels" not in row


def known() -> dict[str, Row]:
    return {row["sk"]: row for row in table.db().query("CHANNEL")}


def from_old(row: Row, name: str, failures: Row | None = None) -> dict[str, Row]:
    """The channels in the old fields of a row. name: the project, or '' for the default ones."""
    confirmed, set_at = row.get("channelsConfirmedAt") or {}, row.get("channelsSetAt") or {}
    out: dict[str, Row] = {}
    if row.get("slackChannel"):
        out[slack_id(row["slackChannel"])] = {"kind": SLACK, "name": row.get("slackLabel") or row["slackChannel"], "slackChannel": row["slackChannel"]}
    if row.get("teamsLabel"):
        out[teams_id(name or "default")] = {"kind": TEAMS, "name": row["teamsLabel"], "slackChannel": ""}
    for one in out.values():
        kind = one["kind"]
        failed = {} if name else (failures or {}).get(f"{kind}-default") or {}
        fresh = failed.get("at", 0) > (set_at.get(kind) or 0) // 1000  # not about the channel before this one
        one.update(teamId="", confirmedAt=confirmed.get(kind) or 0, setAt=set_at.get(kind) or 0, testedAt=0, addedAt=0, addedBy="", lastOkAt=0,
                   problem=str(failed.get("error") or "") if fresh else "", problemAt=failed.get("at", 0) if fresh else 0)
    return out


def of(row: Row, name: str = "", rows: dict[str, Row] | None = None) -> list[Row]:
    """The channels of a project's row (name: the project) or of the default ones (''), in the order they
    were chosen, each with its id and the person to tag there. One that was removed since is left out."""
    if is_old(row):
        old = from_old(row, name)
        rows = known() if rows is None and old else rows or {}
        return [{**one, **(rows.get(i) or {}), "id": i, "mention": row.get("slackMention") or "" if one["kind"] == SLACK else ""} for i, one in old.items()]
    if not row["channels"]:
        return []
    rows = known() if rows is None else rows
    mentions = row.get("mentions") or {}
    return [{**rows[i], "id": i, "mention": mentions.get(i, "")} for i in row["channels"] if i in rows]


def slack_channels(row: Row | None) -> list[str]:
    """The Slack channel ids a row names. Reads nothing."""
    if not row:
        return []
    if is_old(row):
        return [row["slackChannel"]] if row.get("slackChannel") else []
    return [i.removeprefix(f"{SLACK}-") for i in row["channels"] if i.startswith(f"{SLACK}-")]


def slack_links(applied: Row) -> dict[str, dict[str, str]]:
    """Where an agent itself may post: {Slack channel id: {associationId, status}}. Older records held one."""
    old = applied.get("slack") or {}
    first = {old["channel"]: {k: old[k] for k in ("associationId", "status") if k in old}} if old.get("channel") else {}
    return {**first, **(applied.get("slackLinks") or {})}


def adopt() -> dict[str, Row]:
    """Make the CHANNEL rows that old fields still stand for, and return all of them. Two projects with one
    Slack channel share its row, confirmed when either was. Doing it again changes nothing."""
    db, rows = table.db(), known()
    settings = db.get("SETTING", "notify") or {}
    found: dict[str, Row] = {}
    failures = db.get("SETTING", "channel-failures")
    for name, row in [("", settings), *((r["sk"], r) for r in db.query("REPO"))]:
        for i, one in from_old(row, name, failures).items() if is_old(row) else ():
            if i not in rows and one["confirmedAt"] >= found.get(i, one)["confirmedAt"]:
                found[i] = one
    for i, one in found.items():
        if not db.transact([{"put": {"pk": "CHANNEL", "sk": i, **one}, "if": [("pk", "missing")]}]):
            rows[i] = db.get("CHANNEL", i) or one  # another request did it
        else:
            rows[i] = {"pk": "CHANNEL", "sk": i, **one}
    return rows


def name_of(channel_id: str) -> str:
    """What people call it, also for a month after it was removed. '' when nobody knows."""
    db = table.db()
    row = db.get("CHANNEL", channel_id) or db.get("CHANNEL-GONE", channel_id) or {}
    return str(row.get("name") or "")


def in_words(kind: str, name: str) -> str:
    """'#shop-oncall in Slack', or only 'Slack' while its name is the id Slack gives it."""
    app = "Slack" if kind == SLACK else "Teams"
    return app if not name or re.fullmatch(r"[CG][A-Z0-9]{8,12}", name) else f"{name} in {app}"


def went(channel_id: str, at: int, error: str = "") -> list[table.Op]:
    """For the transaction that ends a message to this channel: it arrived at AWS or Teams, or it did not
    (error). Nothing for a channel that is not there (any more)."""
    if not channel_id or not table.db().get("CHANNEL", channel_id):
        return []
    fields = {"problem": error, "problemAt": at} if error else {"lastOkAt": at, "problem": "", "problemAt": 0}
    return [{"update": ("CHANNEL", channel_id), "set": fields, "if": [("pk", "exists")]}]


def problem_of(row: Row) -> str:
    """The last message there failed, and nobody confirmed a test message after that. One plain sentence, or ''."""
    if not row.get("problem") or row.get("problemAt", 0) < max(row.get("confirmedAt", 0), row.get("setAt", 0) // 1000):
        return ""
    return f"The last message could not be sent: {row['problem'].rstrip('.')}. Send a test message."
