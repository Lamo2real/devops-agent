"""The crew room's API for channels: connect one once, then choose who hears what. The rows: ../channels.py.

    GET    /api/channels                    every channel: who uses it, does it work; the alert e-mail
    POST   /api/channels {kind, address, slackTeamId?, name, repo?, default?}
                                            connect one and send a test at once
    PUT    /api/channels/<id> {name?, address?}   another name, or the new link of a Teams channel
    DELETE /api/channels/<id>               off every project; safe to repeat when it was cut off
    POST   /api/channels/<id>/test
    POST   /api/channels/<id>/confirm {arrived?}      "Did it arrive?" false gives the usual causes
    PUT    /api/repos/<name>/owner {channels?, mentions?, link?}   link: true links its agent again, and changes no list
    GET    /api/settings/notify             PUT {channels?, mentions?, alwaysEmail?}: for every project
    POST   /api/settings/notify/test        the alert e-mail; and /confirm {arrived}

channels: [id] replaces the list, mentions: {id: Slack member ID} the people to tag. One left out stays.
address: a link to the Slack channel or its ID, or the link from Teams. slackTeamId goes with it when the crew
room does not know the workspace yet; the answer to one that is missing has the code "need-team".
A Teams link is a password: it is written to Secrets Manager and shown nowhere.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from botocore.exceptions import BotoCoreError, ClientError

from .. import cases, channels, notify, slack
from ..table import db
from . import app, desk_routes, vault

LOG = logging.getLogger(__name__)

MAX_CHOSEN = 10     # channels of one project, and default ones
MAX_CHANNELS = 50
NAME = 80
BUSY_WAIT = 6       # seconds a removal waits for agents somebody else is changing
NOT_GONE = "It is not fully removed: an agent may still post there. Press Remove again."
APPS = {channels.SLACK: "Slack", channels.TEAMS: "Teams"}
NOT_THERE = "This channel is not connected any more. Reload the page to see the latest."
MEMBER = "The person's member ID starts with U, like U0123ABCD. In Slack, open their profile, click ⋮, then Copy member ID."
CAUSES = {
    "slack": ["@Amazon Q is not in the channel. Type /invite @Amazon Q there.",
              "It is the wrong channel. Copy the channel's link again.",
              "The workspace ID is of another Slack workspace. Copy it again in AWS, from the page where Slack was connected.",
              "Slack is not connected to AWS yet. An AWS admin and a Slack admin do that once."],
    "teams": ["The workflow in Teams is turned off or was deleted.",
              "The link belongs to another channel. Copy it again from the workflow.",
              "The person who made the workflow left the team. Add a second owner to it."],
    "email": ["The first e-mail from AWS was not confirmed. Look for 'Subscription Confirmation' and press the link in it.",
              "It is in the spam folder.",
              "ALERT_EMAILS in project.env has another address."],
}

Row = dict[str, Any]
Lists = tuple[list[str], dict[str, str]]  # the ids chosen, and the person to tag in each


def refuse(status: int, message: str, code: str = "") -> Exception:
    return app.HttpError(status, message, code)


# --- who uses which ------------------------------------------------------------------------------

def _title(name: str) -> str:
    return name or "projects without a channel"


def _words(chosen: Lists, rows: dict[str, Row]) -> dict[str, Any]:
    """The choice as the history shows it: ids say nothing to people."""
    names = {i: str((rows.get(i) or {}).get("name") or i) for i in chosen[0]}
    return {"Channels": list(names.values()), "People to tag": ", ".join(f"{who} in {names[i]}" for i, who in chosen[1].items())}


def _write(name: str, step: Callable[[list[str], dict[str, str]], Lists], by: str, what: str = "", always_email: bool | None = None) -> Row:
    """Change who hears about a project (name) or about everything else (''): read, decide, write if
    unchanged, else again. The first write turns old fields into lists. Returns the row."""
    key = ("REPO", name) if name else ("SETTING", "notify")
    for turn in range(cases.TRIES):
        rows, row = channels.adopt(), db().get(*key) or {}
        if name and not row:
            raise refuse(404, "no such repository on the map")
        there = channels.of(row, name, rows)
        before: Lists = [c["id"] for c in there], {c["id"]: c["mention"] for c in there if c["mention"]}
        ids, mentions = step(list(before[0]), dict(before[1]))
        after: Lists = ids, {i: who for i, who in mentions.items() if i in ids and who}
        new: Row = {}
        if after != before:
            new = {"channels": after[0], "mentions": after[1]}
        if not name:
            # Without a confirmed default channel, e-mail always goes out too.
            proven, have = any(rows[i].get("confirmedAt") for i in ids if i in rows), row.get("alwaysEmail") is not False
            want = have if always_email is None else always_email
            if always_email is False and not proven:
                raise refuse(409, "First confirm that a test message arrived in a channel for every project.")
            if (want or not proven) != have:
                new["alwaysEmail"] = want or not proven
        if not new:
            return row
        read = ("channels", "mentions", "alwaysEmail", *channels.OLD_FIELDS)
        same = [(k, "=", row[k]) if k in row else (k, "missing") for k in read] + ([("pk", "exists")] if name else [])
        old = [k for k in channels.OLD_FIELDS if k in row] if "channels" in new else []
        said = [{**(_words(lists, rows) if "channels" in new else {}), **({"alwaysEmail": value} if "alwaysEmail" in new else {})}
                for lists, value in ((before, row.get("alwaysEmail") is not False), (after, new.get("alwaysEmail")))]
        if db().transact([{"update": key, "set": new, **({"remove": old} if old else {}), "if": same},
                          cases.log_op(by, what or f"who hears about {_title(name)}", *said)]):
            return {**{k: v for k, v in row.items() if k not in old}, **new}
        cases._pause_between(turn)
    raise cases.Busy("the channels could not be stored")


def _used_by(channel_id: str) -> list[str]:
    """The projects that chose this channel, and '' when it is a default one."""
    places = [("", db().get("SETTING", "notify") or {}), *((r["sk"], r) for r in db().query("REPO"))]
    return [name for name, row in places if channel_id in _ids(row, name)]


def _ids(row: Row, name: str) -> list[str]:
    return list(channels.from_old(row, name)) if channels.is_old(row) else row["channels"]


def of_agent(data: Row) -> Row:
    """channels and mentions as the page sends them, checked. {} when it sends neither."""
    out: Row = {}
    if {*channels.OLD_FIELDS, "teamsUrl"} & set(data):  # a page from before there could be several
        raise refuse(400, "This page is from an older version. Reload it to see the latest.")
    if not {"channels", "mentions"} & set(data):
        return out
    rows = channels.adopt()
    if "channels" in data:
        wanted = data["channels"]
        if not isinstance(wanted, list) or not all(isinstance(i, str) for i in wanted):
            raise refuse(400, "channels: a list of ids")
        if len(set(wanted)) > MAX_CHOSEN:
            raise refuse(400, f"Choose at most {MAX_CHOSEN} channels.")
        if set(wanted) - set(rows):
            raise refuse(400, NOT_THERE)
        out["channels"] = list(dict.fromkeys(wanted))
    if "mentions" in data:
        wanted = data["mentions"]
        if not isinstance(wanted, dict) or not all(isinstance(who, str) for who in wanted.values()):
            raise refuse(400, "mentions: a member ID for each channel")
        people = {i: who.strip().upper() for i, who in wanted.items() if who.strip()}
        if any((rows.get(i) or {}).get("kind") != channels.SLACK for i in people):
            raise refuse(400, "A person can be tagged only in a Slack channel that is connected.")
        if not all(slack.USER_ID.match(who) for who in people.values()):
            raise refuse(400, MEMBER)
        out["mentions"] = people
    return out


def choose(name: str, lists: Row, by: str, always_email: bool | None = None, heard: Any = None) -> Row:
    """Store what of_agent() returned for a project, or for everything else (''). heard: the lists the
    page chose from. When they are not the ones stored now, somebody else changed them meanwhile."""
    def step(ids: list[str], mentions: dict[str, str]) -> Lists:
        now = {"channels": ids, "mentions": mentions}
        if heard is not None and heard != now and {**now, **lists} != now:
            raise refuse(409, f"Who hears about {name} was changed while you were editing. Look over what changed, then save again.")
        ids = lists.get("channels", ids)
        people = lists.get("mentions", mentions)
        if "mentions" in lists and set(people) - set(ids):
            raise refuse(400, "Choose the channel first, then the person to tag.")
        return ids, people
    return _write(name, step, by, always_email=always_email)


# --- what the page sees --------------------------------------------------------------------------

def slack_team() -> str:
    """The Slack workspace of this crew room, or "" while nobody said which."""
    team = cases.setting("slack").get("teamId") or os.environ.get("SLACK_TEAM_ID", "")
    return team if slack.TEAM_ID.match(team) else ""


def of_repo(row: Row, rows: dict[str, Row] | None = None) -> Row:
    """The fields about channels of a project on the board."""
    there = channels.of(row, row["name"], rows)
    return {"channels": [_short(c) for c in there], "mentions": {c["id"]: c["mention"] for c in there if c["mention"]}}


def for_every(rows: dict[str, Row]) -> list[Row]:
    """The channels of every project without its own, for the board."""
    return [_short(c) for c in channels.of(cases.setting("notify"), "", rows)]


def _short(c: Row) -> Row:
    return {"id": c["id"], "kind": c["kind"], "name": c["name"], "confirmedAt": c["confirmedAt"]}


WORST_FIRST = ("invalid", "pending-confirmation", "one-only", "not-registered", "valid", "off")


def _agent_posts(channel: str, agents: list[Row]) -> str:
    """What the agents of the projects that use this Slack channel do there themselves."""
    states = {"off"}
    for applied in (a.get("applied") or {} for a in agents):
        if not applied.get("agentSpaceId"):
            continue
        link = channels.slack_links(applied).get(channel)
        states.add((link.get("status") or "valid") if link else "not-registered" if applied.get("slackOff") else "one-only" if applied.get("slackOne") else "off")
    return next(s for s in WORST_FIRST if s in states)


def _all(req: Any) -> dict[str, Any]:
    store, rows = req.deps["store"], channels.adopt()
    repos, settings = store.list("REPO"), cases.setting("notify")
    with ThreadPoolExecutor(10) as pool:
        agents = {a["id"]: a for a in pool.map(lambda a: app.refresh_slack(a, desk_routes.wants_fresh(req.event)), store.list("AGENT"))}
    uses = [("", channels.of(settings, "", rows)), *((r["name"], channels.of(r, r["name"], rows)) for r in repos)]
    on = {r["name"]: agents.get(r.get("agent") or "") for r in repos}

    def one(i: str, row: Row) -> Row:
        mine = {name: next(c for c in there if c["id"] == i) for name, there in uses if any(c["id"] == i for c in there)}
        used = sorted(name for name in mine if name)
        return {"id": i, "kind": row["kind"], "name": row["name"], "confirmedAt": row["confirmedAt"], "lastOkAt": row["lastOkAt"],
                "problem": channels.problem_of(row) or (NOT_GONE if row.get("removing") and not mine else ""), "usedBy": used, "default": "" in mine,
                "mentions": {name: c["mention"] for name, c in mine.items() if c["mention"]},
                "agentPosts": _agent_posts(row["slackChannel"], [on[n] for n in used if on[n]]) if row["kind"] == channels.SLACK else "off"}
    view = notify_view()
    return {"channels": sorted((one(i, row) for i, row in rows.items()), key=lambda c: (rows[c["id"]]["addedAt"], c["name"].lower(), c["id"])),
            "defaults": [c["id"] for c in uses[0][1]], "slackTeamId": slack_team(),
            "email": {"set": view["emailsSet"], "confirmedAt": view["emailConfirmedAt"], "problem": view["emailProblem"], "always": view["alwaysEmail"]}}


def listing(req: Any) -> dict[str, Any]:
    return app.respond(200, _all(req))


def _shown(req: Any, channel_id: str) -> Row:
    return next((c for c in _all(req)["channels"] if c["id"] == channel_id), {})


# --- connect, rename, remove ---------------------------------------------------------------------

def _row(channel_id: str) -> Row:
    row = channels.adopt().get(channel_id)
    if not row:
        raise refuse(404, NOT_THERE)
    return row


def _address(data: Row, rows: dict[str, Row]) -> tuple[str, str]:
    """(Slack channel, workspace) from what a person pasted. Says so when only the workspace is missing. A crew
    room has one workspace; it can only change while no channel of the old one works."""
    try:
        found = slack.parse_address(desk_routes._text(data, "address", 500))
    except slack.NotAnAddress as exc:
        raise refuse(400, str(exc)) from exc
    typed, stored = desk_routes._text(data, "slackTeamId", 20).upper(), slack_team()
    if typed and not slack.TEAM_ID.match(typed):
        raise refuse(400, "The workspace ID starts with T, like T0123ABCD. AWS shows it on the page where you connected Slack.", "need-team")
    team = found["team"] or typed or stored
    if not team:
        raise refuse(400, "We also need the workspace ID of your Slack. It starts with T.", "need-team")
    if stored and team != stored and any(r["kind"] == channels.SLACK and r["confirmedAt"] for r in rows.values()):
        raise refuse(409, "This channel is in another Slack workspace. One crew room works with one workspace.")
    return found["channel"], team


def _connect_slack(req: Any, channel: str, team: str, name: str, rows: dict[str, Row]) -> tuple[str, bool]:
    """Set the channel up in AWS and make its row. (id, is it new)"""
    try:
        req.deps["slack_setup"](channel, team)
    except slack.SlackSetupError as exc:
        raise refuse(409, str(exc)) from exc
    if team != slack_team():
        cases.save("SETTING", "slack", {"teamId": team}, req.user, "the Slack workspace")
    i = channels.slack_id(channel)
    if i not in rows and _new_row(req, i, {"kind": channels.SLACK, "name": name or channel, "slackChannel": channel, "teamId": team}):
        return i, True
    there = db().get("CHANNEL", i) or {}
    if there.get("removing"):
        db().transact([{"update": ("CHANNEL", i), "set": {"removing": False}, "if": [("pk", "exists")]}])
    if there and team != (there.get("teamId") or team):  # it was set up for a wrong workspace before
        _changed(req, i, {"teamId": team}, f"the workspace of {channels.in_words(channels.SLACK, there['name'])}")
    if name and (there.get("name") == channel or not there.get("confirmedAt")):  # only its id for a name, or still being set up
        _rename(req, i, name)
    return i, False


def _new_row(req: Any, i: str, fields: Row) -> bool:
    row = {"slackChannel": "", "teamId": "", "confirmedAt": 0, "testedAt": 0, "lastOkAt": 0, "problem": "", "problemAt": 0, **fields,
           "setAt": req.deps["now_ms"](), "addedAt": req.now, "addedBy": req.user}
    return db().transact([{"put": {"pk": "CHANNEL", "sk": i, **row}, "if": [("pk", "missing")]},
                          cases.log_op(req.user, f"connected {channels.in_words(row['kind'], row['name'])}", "", "")])


def _connect_teams(req: Any, url: str, name: str) -> str:
    """Keep the link as a secret and make the channel's row. The link goes first: a row without one is broken."""
    i = f"{channels.TEAMS}-{secrets.token_hex(8)}"
    secret = channels.secret_name(os.environ["NAME_PREFIX"], i)
    desk_routes.save_secret(req, secret, url)
    try:
        made = _new_row(req, i, {"kind": channels.TEAMS, "name": name or "Teams channel", "linkHash": _hash(url)})
    except Exception:
        forget_teams_link(req.deps, secret)
        raise
    if not made:
        forget_teams_link(req.deps, secret)
        raise cases.Busy("this Teams channel could not be stored")
    return i


def _hash(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()


def _with_link(req: Any, url: str, rows: dict[str, Row]) -> str:
    """The channel that has this link already, or ''. One from before we kept the hash is looked up by its secret."""
    for i, row in rows.items():
        if row["kind"] != channels.TEAMS:
            continue
        have = row.get("linkHash")
        if not have:
            try:
                have = _hash(vault.read(req.deps["secrets"], channels.secret_name(os.environ["NAME_PREFIX"], i)) or "")
            except (ClientError, BotoCoreError):
                LOG.warning("a Teams link could not be read", exc_info=True)
        if have == _hash(url):
            return i
    return ""


def _link(req: Any, url: str) -> str:
    problem = req.deps["teams"]().check_url(url)
    if problem:
        raise refuse(400, problem)
    return url


def connect(req: Any) -> dict[str, Any]:
    data = req.body()
    kind, name, repo = data.get("kind"), desk_routes._text(data, "name", NAME), desk_routes._text(data, "repo", 100)
    if kind not in APPS:
        raise refuse(400, "kind: slack or teams")
    if repo and not db().get("REPO", repo):
        raise refuse(400, f"{repo} is not a project in the crew room. Add it first.")
    rows = channels.adopt()
    default = desk_routes._flag(data, "default") if "default" in data else False
    wanted_in = [*([repo] if repo else []), *([""] if default or not rows else [])]  # the first one ever is for everything
    if kind == channels.SLACK:
        channel, team = _address(data, rows)
        known = channels.slack_id(channel)
    else:
        url = _link(req, desk_routes._text(data, "address", 2000))
        known = _with_link(req, url, rows)
    if known not in rows and len(rows) >= MAX_CHANNELS:
        raise refuse(409, f"A crew room can have {MAX_CHANNELS} channels. Remove one first.")
    for place in wanted_in:  # looked at before anything is made
        chosen = _ids(db().get(*(("REPO", place) if place else ("SETTING", "notify"))) or {}, place)
        if known not in chosen and len(chosen) >= MAX_CHOSEN:
            raise refuse(409, f"There are {MAX_CHOSEN} channels here already. Take one off first.")
    if kind == channels.SLACK:
        i, new = _connect_slack(req, channel, team, name, rows)
    elif known:  # the same link again is the same channel
        i, new = known, False
        if name and not rows[i]["confirmedAt"]:
            _rename(req, i, name)
    else:
        i, new = _connect_teams(req, url, name), True
    for place in wanted_in:
        _write(place, lambda ids, people: (ids if i in ids else [*ids, i], people), req.user)
    if repo and kind == channels.SLACK:
        app.relink_agent(repo)
    problem = _try(req, _row(i))
    return app.respond(201 if new else 200, {"channel": _shown(req, i), "tested": not problem, "problem": problem})


def _rename(req: Any, i: str, name: str) -> None:
    old = (db().get("CHANNEL", i) or {}).get("name", "")
    if old != name and not db().transact([{"update": ("CHANNEL", i), "set": {"name": name}, "if": [("pk", "exists")]},
                                          cases.log_op(req.user, "the name of a channel", old, name)]):
        raise refuse(404, NOT_THERE)


def _changed(req: Any, i: str, new: Row, what: str) -> None:
    """The channel is another one now, so an answer to an older test does not count."""
    row = db().get("CHANNEL", i) or {}
    new = {**new, "setAt": max(req.deps["now_ms"](), row.get("setAt", 0) + 1), "confirmedAt": 0, "testedAt": 0, "problem": "", "problemAt": 0}
    if not db().transact([{"update": ("CHANNEL", i), "set": new, "if": [("pk", "exists")]}, cases.log_op(req.user, what, "", "")]):
        raise refuse(404, NOT_THERE)
    _email_too(req.user)


def change(req: Any, channel_id: str) -> dict[str, Any]:
    row, data = _row(channel_id), req.body()
    name, address = desk_routes._text(data, "name", NAME), desk_routes._text(data, "address", 2000)
    if "name" in data and not name or not name and not address:
        raise refuse(400, "Give the channel a name.")
    if address:
        if row["kind"] != channels.TEAMS:
            raise refuse(400, "Only a Teams channel can get another link. Connect the other Slack channel instead.")
        other = _with_link(req, _link(req, address), channels.known())
        if other not in ("", channel_id):
            raise refuse(409, f"This link belongs to {channels.known()[other]['name']}, which is connected already.")
        desk_routes.save_secret(req, channels.secret_name(os.environ["NAME_PREFIX"], channel_id), address)
        _changed(req, channel_id, {"linkHash": _hash(address)}, f"a new link for {channels.in_words(row['kind'], row['name'])}")
    if name:
        _rename(req, channel_id, name)
    return app.respond(200, {"channel": _shown(req, channel_id)})


def remove(req: Any, channel_id: str) -> dict[str, Any]:
    """In this order, so that a removal that was cut off can be repeated: nobody uses it, no agent is linked
    to it, its row is gone, its secret is gone."""
    row = channels.adopt().get(channel_id)
    if not row and not db().get("CHANNEL-GONE", channel_id):
        raise refuse(404, NOT_THERE)
    used = _used_by(channel_id)
    for name in used:
        _take_off(name, channel_id, req.user)
    if channel_id.startswith(channels.SLACK):
        _unlink(req, channel_id, used, (row or {}).get("name", "The channel"))
    _forget(req.deps, channel_id, req.user, req.now)
    return app.respond(200, {"ok": True})


def _unlink(req: Any, channel_id: str, used: list[str], name: str) -> None:
    """No agent posts there itself any more. While one does the channel stays in the list, so that it can be removed again."""
    store, until = req.deps["store"], time.monotonic() + BUSY_WAIT
    there = channel_id.removeprefix(channels.slack_id(""))
    on = {(store.get("REPO", repo) or {}).get("agent") for repo in used if repo}
    busy, stays = [], []
    for agent in store.list("AGENT"):
        if agent["id"] not in on and there not in channels.slack_links(agent.get("applied") or {}):
            continue
        # A page that looks at the links holds the agent for a moment.
        while (how := app.move_slack(agent["id"])[0]) == "later" and time.monotonic() < until:
            time.sleep(0.2)
        (busy if how == "later" else stays if how == "failed" else []).append(agent["name"])
    if not busy and not stays:
        return
    db().transact([{"update": ("CHANNEL", channel_id), "set": {"removing": True}, "if": [("pk", "exists")]}])
    if stays:
        raise refuse(502, f"{name} is not fully removed: AWS did not take it off {' and '.join(stays)}. Try again in a moment.")
    raise refuse(409, f"{name} is not fully removed: {' and '.join(busy)} is starting up right now. Try again in a moment.")


def _take_off(name: str, channel_id: str, by: str) -> None:
    _write(name, lambda ids, people: ([i for i in ids if i != channel_id], people), by)


def _forget(d: Row, channel_id: str, by: str, now: int) -> None:
    """Drop the row (its name stays for messages that wait), then the Teams link."""
    row = db().get("CHANNEL", channel_id)
    if row:
        db().transact([{"delete": ("CHANNEL", channel_id)},
                       {"put": {"pk": "CHANNEL-GONE", "sk": channel_id, "name": row["name"], "expires_at": now + channels.KEEP_GONE}},
                       cases.log_op(by, f"removed {channels.in_words(row['kind'], row['name'])}", "", "")])
    if channel_id.startswith(channels.TEAMS):
        forget_teams_link(d, channels.secret_name(os.environ["NAME_PREFIX"], channel_id))


def forget_teams_link(d: Row, secret: str) -> None:
    """Nothing uses it any more; one that cannot be deleted now is deleted with the stack."""
    try:
        vault.forget(d["secrets"], secret)
    except (ClientError, BotoCoreError):
        LOG.warning("a Teams link that is not used any more was not deleted", exc_info=True)


def project_removed(d: Row, name: str, row: Row, by: str) -> None:
    """A project is gone. Channels stay connected, but the Teams link that was made for this project alone goes with it."""
    own = channels.teams_id(name)
    if own in _ids(row, name) and not _used_by(own):
        _forget(d, own, by, d["now_ms"]() // 1000)


# --- did it arrive -------------------------------------------------------------------------------

def _try(req: Any, row: Row) -> str:
    """Send a test message. '' when it went out, else why not in one sentence."""
    i, kind = row["sk"], row["kind"]
    note = notify.note("test", notify.TEST, "Test: this is how a message looks. Nothing is wrong.",
                       happened=f"If you can read this, messages for {row['name']} arrive here.")
    try:
        if kind == channels.SLACK:
            req.deps["slack_publish"](row["slackChannel"], slack.render(note, {}))
        else:
            url = vault.read(req.deps["secrets"], channels.secret_name(os.environ["NAME_PREFIX"], i))
            if not url:
                raise notify.NotDelivered("The Teams link is missing. Paste it again.")
            teams = req.deps["teams"]()
            teams.post(url, teams.card(note, {}))
    except Exception as exc:  # noqa: BLE001 - whatever it was, the person has to know it did not go out
        LOG.warning("test message to %s failed: %s", i, type(exc).__name__)
        return str(exc) if isinstance(exc, notify.NotDelivered) else (
            f"The test message to {APPS[kind]} could not be sent. Check how the channel is set up.")
    db().transact([{"update": ("CHANNEL", i), "set": {"testedAt": req.deps["now_ms"]()}, "if": [("pk", "exists")]}])
    return ""


def _set_up_again(req: Any, row: Row) -> str:
    """What was deleted or refused in AWS since is made again before a test. '' or why it could not be."""
    if row["kind"] != channels.SLACK:
        return ""
    try:
        req.deps["slack_setup"](row["slackChannel"], row["teamId"] or slack_team())
    except slack.SlackSetupError as exc:
        return str(exc)
    for name in filter(None, _used_by(row["sk"])):
        agent = req.deps["store"].get("AGENT", (db().get("REPO", name) or {}).get("agent") or "") or {}
        if (channels.slack_links(agent.get("applied") or {}).get(row["slackChannel"]) or {}).get("status") == "invalid":
            app.relink_agent(name)
    return ""


def test(req: Any, channel_id: str) -> dict[str, Any]:
    row = _row(channel_id)
    problem = _set_up_again(req, row) or _try(req, row)
    desk_routes._log(req, f"test message to {channels.in_words(row['kind'], row['name'])}")
    return app.respond(200, {"sent": not problem, "problem": problem})


def _answer(req: Any, row: Row, arrived: bool, what: str) -> None:
    """What the person saw. False when the channel was changed or removed since it was read."""
    new = {"confirmedAt": req.now, "problem": "", "problemAt": 0} if arrived else {"confirmedAt": 0}
    if not db().transact([{"update": ("CHANNEL", row["sk"]), "set": new, "if": [("setAt", "=", row["setAt"])]},
                          cases.log_op(req.user, f"{what}: {'it arrived' if arrived else 'it did not arrive'}", "", "")]):
        raise refuse(409, "The channel was changed meanwhile. Send a new test message.")
    if not arrived:
        _email_too(req.user)


def _email_too(by: str) -> None:
    """The alert e-mail may be the only way now: without a confirmed default channel it is on."""
    _write("", lambda ids, people: (ids, people), by, "alert e-mails")


def confirm(req: Any, channel_id: str) -> dict[str, Any]:
    row, data = _row(channel_id), req.body()
    arrived = desk_routes._flag(data, "arrived") if "arrived" in data else True
    if not row["testedAt"]:
        raise refuse(409, "Send a test message first.")
    _answer(req, row, arrived, f"test message to {channels.in_words(row['kind'], row['name'])}")
    return app.respond(200, {"channel": _shown(req, channel_id), **({} if arrived else {"causes": CAUSES[row["kind"]]})})


# --- for every project, and the alert e-mail -------------------------------------------------------

def emails_set() -> bool:
    return os.environ.get("ALERT_EMAILS_SET") == "true"


def notify_view(*, reads_only: bool = False) -> dict[str, Any]:
    rows = channels.known() if reads_only else channels.adopt()
    row, failed = cases.setting("notify"), cases.setting("channel-failures").get(notify.EMAIL) or {}
    there, confirmed = channels.of(row, "", rows), row.get("emailConfirmedAt", 0)
    problem = channels.problem_of({"problem": failed.get("error"), "problemAt": failed.get("at", 0), "confirmedAt": confirmed})
    return {"channels": [{**_short(c), "problem": channels.problem_of(c)} for c in there],
            "alwaysEmail": row.get("alwaysEmail") is not False, "emailConfirmedAt": confirmed,
            "emailsSet": emails_set(), "emailProblem": problem if emails_set() else ""}


def get_notify(req: Any) -> dict[str, Any]:
    return app.respond(200, notify_view())


def set_notify(req: Any) -> dict[str, Any]:
    data = req.body()
    always = desk_routes._flag(data, "alwaysEmail") if "alwaysEmail" in data else None
    lists = of_agent(data)
    if lists or always is not None:
        choose("", lists, req.user, always)
    return app.respond(200, notify_view())


def set_owner(req: Any, name: str) -> dict[str, Any]:
    data = req.body()
    desk_routes._repo(req, name)
    link = "link" in data and desk_routes._flag(data, "link")
    lists = of_agent(data)
    if lists:
        choose(name, lists, req.user)
    moved = app.relink_agent(name) if "channels" in data or link else "none"
    return app.respond(200, {**desk_routes.public_repo(desk_routes._repo(req, name)), "agentSlack": moved})


def test_notify(req: Any) -> dict[str, Any]:
    """The desk sends it: only the desk may write to the alerts topic."""
    _has_email()
    note = notify.note("test", notify.TEST, "Test: this is how a message looks. Nothing is wrong.",
                       happened="If you can read this, alert e-mails arrive here.")
    cases.tell(f"test-{req.deps['now_ms']()}", note, to=[notify.EMAIL], also=[cases.log_op(req.user, "test e-mail", "", "")])
    return app.respond(200, {"sent": True})


def _has_email() -> None:
    if not emails_set():
        raise refuse(409, "No alert e-mail is set. An admin can set ALERT_EMAILS in project.env.")


def confirm_notify(req: Any) -> dict[str, Any]:
    arrived = desk_routes._flag(req.body(), "arrived")
    _has_email()
    cases.save("SETTING", "notify", {"emailConfirmedAt": req.now if arrived else 0}, req.user,
               f"test message to email: {'it arrived' if arrived else 'it did not arrive'}")
    return app.respond(200, {**notify_view(), **({} if arrived else {"causes": CAUSES["email"]})})


ROUTES: list[tuple[str, dict[str, Callable[..., dict[str, Any]]]]] = [
    (r"/api/channels", {"GET": listing, "POST": connect}),
    (rf"/api/channels/({channels.ID.pattern})", {"PUT": change, "DELETE": remove}),
    (rf"/api/channels/({channels.ID.pattern})/test", {"POST": test}),
    (rf"/api/channels/({channels.ID.pattern})/confirm", {"POST": confirm}),
    (r"/api/repos/([^/]+)/owner", {"PUT": set_owner}),
    (r"/api/settings/notify", {"GET": get_notify, "PUT": set_notify}),
    (r"/api/settings/notify/test", {"POST": test_notify}),
    (r"/api/settings/notify/confirm", {"POST": confirm_notify}),
]
