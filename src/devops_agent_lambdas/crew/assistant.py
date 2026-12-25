"""Help: the assistant that knows this app. Its routes, its records, its daily limit and its background task.

    GET    /api/assistant?after=<key>        state, conversation, what is left for today, limits, voice
    POST   /api/assistant/messages           ask; the answer is written in the background
    POST   /api/assistant/stop               stop the answer that is being written
    DELETE /api/assistant/messages           a new conversation: deletes the lines and the files
    PUT    /api/assistant/switch {on}        Help for everybody, on or off
    POST   /api/assistant/check              one tiny question to the model, for the Setup screen
    GET    /api/assistant/guide[/<part>]     the guide, without the model
    POST   /api/assistant/files {name, size, type}, PUT /files/<id>/<n>, DELETE /files/<id>
    POST   /api/assistant/listen {language}, /listen/<id>/end, /clean {text, language}, /speech {text, language}

Help cannot change anything: assistant_places.look() only reads, and with the rights of the person who asks.
A conversation and its files belong to one person, by the `sub` of the sign-in.

    pk = HELP#<sub>      sk = <ms>-0 | <ms>-1   a question, and its answer (30 days)
    pk = HELPSTATE       sk = <sub>             answering: the question being answered; stop: the one to stop
                         sk = slot-1 .. slot-3  the answers written at this moment, for the whole team, and the
                                                money booked for each (held, on the day of the COUNT key heldOn)
    pk = HELPFILE#<sub>  sk = <id>              a file (24 hours); its content is in S3 as <sub>/<id>
    pk = HELPTALK#<sub>  sk = <id>              a listening session (1 day)
    pk = COUNT           sk = <day>#help        n: millionths of a USD booked or spent today
    pk = SETTING         sk = assistant         on, by, at; problem, problemAt, okAt

Questions, answers, file names and signed addresses are never logged. An error text from AWS can hold the
question, so _log() writes only its class, its code and the request's number, and nothing in Help's files
logs a traceback.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import time
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Callable

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from .. import cases, notify
from ..table import db
from . import app, assistant_files as files, assistant_model as model, assistant_places as places, assistant_voice as voice, auth, desk_routes, guides

LOG = logging.getLogger(__name__)
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger("botocore").setLevel(logging.INFO)  # its DEBUG lines hold whole requests and signed addresses

LIMITS = {"pictures": 20, "pictureBytes": 3_750_000, "documents": 5, "documentBytes": 4_500_000, "totalBytes": 14_000_000,
          "text": 8_000, "partBytes": 3_000_000}
PART_BODY = 3_100_000
FILES_WAITING = 60
FILES_IN_ONE = 60             # text files have no limit of their own but the 14 MB
ASK_OVER = 500_000            # millionths of a USD: files that cost more ask first
LISTENS_MOST = 40             # addresses for listening one person gets in an hour
SLOTS = ("slot-1", "slot-2", "slot-3")
STALE_MS = 15 * 60 * 1000     # as long as this Lambda may run
KEEP_LINES, KEEP_FILES, KEEP_TALKS, KEEP_COUNT = 30 * 86_400, 86_400, 86_400, 7 * 86_400
REMEMBERED = 10               # earlier questions the model gets
FILES_FROM = 2                # earlier questions whose files it can still see
PROBLEM_FOR = 15 * 60 * 1000  # a problem in AWS is shown so long; then a question may find out that it is gone
TICKET = "help"               # the end of the COUNT key

KEY = re.compile(r"\d{13}-[01]")
ASK_ID = re.compile(r"[0-9a-f-]{16,40}")
FILE_ID = re.compile(r"[0-9a-f]{32}")
FIELD = re.compile(r"[A-Za-z0-9_. -]{0,100}")
OFF = "Help is not turned on here."


class Refusal(Exception):
    """An answer with a code the page acts on."""

    def __init__(self, status: int, error: str, **more: Any):
        super().__init__(error)
        self.status, self.body = status, {"error": error, **more}


def aws() -> dict[str, Callable[[], Any]]:
    """The AWS clients of Help, each made when it is first used. Tests and crew-dev put their own in deps."""
    def once(make: Callable[[], Any]) -> Callable[[], Any]:
        return lru_cache(maxsize=1)(make)

    # Trying again is done by assistant_model: only while no word of the answer has arrived.
    slow = Config(retries={"total_max_attempts": 1}, connect_timeout=5, read_timeout=300)
    quick = Config(retries={"total_max_attempts": 1}, connect_timeout=1, read_timeout=3)
    usual = Config(retries={"mode": "standard", "max_attempts": 3}, connect_timeout=5, read_timeout=30)
    return {
        "help_model": once(lambda: boto3.client("bedrock-runtime", config=slow)),
        "help_quick": once(lambda: boto3.client("bedrock-runtime", config=quick)),
        "help_files": once(lambda: boto3.client("s3", config=usual)),
        "help_speech": once(lambda: boto3.client("polly", region_name=voice.region(), config=usual)),
        "help_credentials": lambda: boto3.Session().get_credentials().get_frozen_credentials(),
    }


def _log(where: str, exc: BaseException) -> None:
    """The only way anything here logs an error. Never the text of it."""
    response = getattr(exc, "response", None) or {}
    LOG.error("help %s failed: %s %s, AWS request %s, reference %s", where, type(exc).__name__, model.aws_code(exc) or "-",
              re.sub(r"[^A-Za-z0-9-]", "", str(response.get("ResponseMetadata", {}).get("RequestId", "")))[:80] or "-", app.reference() or "-")


# --- on, off, and today's limit ------------------------------------------------------------------

def model_id() -> str:
    return os.environ.get("ASSISTANT_MODEL_ID", "")


def clean_model_id() -> str:
    return os.environ.get("ASSISTANT_CLEAN_MODEL_ID", "") or model_id()


def ears() -> str:
    """The one address outside AWS_REGION that the browser may open, or ''."""
    return f"wss://{voice.host(voice.region())}" if model_id() and voice.region() else ""


def available() -> bool:
    """Is there a Help button? (GET /api/board)"""
    return bool(model_id()) and cases.setting("assistant").get("on") is not False


def _limit() -> int:
    """Today's limit in millionths of a USD."""
    return places._number("ASSISTANT_DAILY_USD", 5) * 1_000_000


def _count_key(now_ms: int) -> str:
    return f"{datetime.fromtimestamp(now_ms / 1000, timezone.utc):%Y-%m-%d}#{TICKET}"


def _used(now_ms: int) -> int:
    """Spent today, and booked for the answers that are being written."""
    return max(0, (db().get("COUNT", _count_key(now_ms)) or {}).get("n", 0))


def _held(now_ms: int, day: str = "", but: int = 0) -> int:
    """Booked for answers that are being written. Most of it comes back. One whose Lambda died counts as spent
    as soon as its place is free again. but: leave this question out."""
    return sum(x.get("held", 0) for x in db().query("HELPSTATE", "slot-")
               if x.get("busyAt", 0) > now_ms - STALE_MS and x.get("heldOn") == (day or _count_key(now_ms)) and x["busyAt"] != but)


def _spent(now_ms: int) -> int:
    return max(0, _used(now_ms) - _held(now_ms))


def _plain() -> int:
    """What a short question without files books."""
    return model.question(model_id(), model.system_tokens() + 500)


def _booking(amount: int, now_ms: int) -> dict[str, Any]:
    """The write that books an amount, if it fits. '<=?' also holds on a day without a record, so the caller
    first checks that the amount is not over the whole limit."""
    return {"update": ("COUNT", _count_key(now_ms)), "add": {"n": amount}, "set": {"expires_at": now_ms // 1000 + KEEP_COUNT},
            "if": [("n", "<=?", _limit() - amount)]}


class Purse:
    """Money booked for one piece of work. settle() gives back what it did not cost, or adds what was missing."""

    def __init__(self, now_ms: int, booked: int = 0, day: str = "", at: int = 0, slot: str = ""):
        self.now_ms, self.booked, self.day, self.at, self.slot = now_ms, booked, day or _count_key(now_ms), at, slot

    def book(self, amount: int) -> bool:
        op = {**_booking(amount, self.now_ms), "update": ("COUNT", self.day)}
        mine = [{"update": ("HELPSTATE", self.slot), "add": {"held": amount}, "if": [("busyAt", "=", self.at)]}] if self.slot else []
        if amount > _limit() or not db().transact([op, *mine]):
            return False
        self.booked += amount
        return True

    def settle(self, spent: int) -> None:
        if spent != self.booked:
            db().transact([{"update": ("COUNT", self.day), "add": {"n": spent - self.booked}}])
        self.booked = spent
        try:
            self._tell()
        except Exception as exc:  # noqa: BLE001 - the answer matters more than the message about money
            _log("limit message", exc)

    def _tell(self) -> None:
        """At 80 % of the limit, or earlier when no more question fits, the default channel hears it, once a day.
        Money that is only booked does not count."""
        row = db().get("COUNT", self.day) or {}
        most = min(_limit() * 8 // 10, _limit() - _plain())
        if row.get("told") or row.get("n", 0) < most:
            return
        spent = row.get("n", 0) - _held(self.now_ms, self.day, but=self.at)
        if spent < most:
            return
        note = notify.note("help-80", notify.UPDATE, f"Help has used {spent / 1e6:.2f} of today's {_limit() // 1_000_000} USD.",
                           waiting="When one more question may not fit, Help stops until midnight UTC. Alarms and tickets are not affected. "
                                   "An admin can change ASSISTANT_DAILY_USD.")
        cases.tell(f"help-{self.day[:10]}", note, also=[{"update": ("COUNT", self.day), "set": {"told": 1}, "if": [("told", "missing")]}])


def _no_money(amount: int, now_ms: int) -> Refusal:
    """Why this amount cannot be booked. Only code budget means that today's money is used up."""
    limit, spent = _limit(), _spent(now_ms)
    needs, day = f"about {math.ceil(amount / 10_000) / 100:.2f} USD", limit // 1_000_000
    if amount > limit:
        if _plain() > limit:
            return Refusal(413, f"One question can need {needs}, and the limit for a day is {day} USD. Ask your admin to raise ASSISTANT_DAILY_USD.")
        return Refusal(413, f"This is too long for the limit of {day} USD a day: it can need {needs}. Send a smaller part of it.")
    if spent + amount <= limit:
        return Refusal(429, "Help is answering others. Your question is sent as soon as it can.", code="queue")
    if amount > _plain() and spent + _plain() <= limit:
        return Refusal(429, f"This can need {needs}, and {(limit - spent) / 1e6:.2f} USD is left today. Send a smaller part of it, "
                       "start a new conversation, or wait until tomorrow.")
    return Refusal(429, f"Help has reached today's limit of {day} USD.", code="budget")


def _problem(problem: str, now_ms: int) -> None:
    """Remember what AWS says about the model, for the Setup screen and for the others."""
    row = cases.setting("assistant")
    if problem:
        new = {"problem": problem, "problemAt": now_ms}
    elif row.get("problem") or row.get("okAt", 0) < now_ms - 3_600_000:
        new = {"problem": "", "okAt": now_ms}
    else:
        return
    db().transact([{"update": ("SETTING", "assistant"), "set": new}])  # a finding, not a change by a person


def setup_step() -> tuple[str, str]:
    """(state, the one next step) for the Setup screen."""
    row = cases.setting("assistant")
    if not model_id():
        return "off", "Optional. Answers questions about this app. It adds cost and needs an AWS administrator. Part 12.5 of the guide has the steps."
    if row.get("on") is False:
        return "off", "It is switched off for everybody. Switch it on here."
    if row.get("problem") == "starting":
        return "warn", "AWS is still turning the model on. It can take 15 minutes. Then press Check Help."
    if row.get("problem") == "model-access":
        return "warn", "AWS has not turned the model on. An admin runs make bootstrap ONLY=help-models. Still refused after that: ask AWS Sales."
    if row.get("problem"):
        return "warn", "The app may not use the model yet. An AWS admin runs Part 6 of the guide again, then runs the last deploy again."
    if not row.get("okAt"):
        return "warn", "Press Check Help to see if it works."
    return "ok", ""


# --- the conversation ----------------------------------------------------------------------------

def _lines(req: desk_routes.Request, sub: str, after: str = "") -> list[dict[str, Any]]:
    """Lines that are not expired, oldest first. The line at `after` comes again: it may still be growing."""
    store, pk = req.deps["store"], f"HELP#{sub}"
    found = store.list(pk, since=after, limit=200) if after else list(reversed(store.list(pk, limit=200, newest_first=True)))
    return [x for x in found if x.get("expires_at", 0) > req.now]


def _live(sub: str, now_ms: int) -> int:
    """The question that is being answered for this person, or 0."""
    at = (db().get("HELPSTATE", sub) or {}).get("answering", 0)
    return at if at > now_ms - STALE_MS else 0


def _file_rows(req: desk_routes.Request, sub: str) -> dict[str, dict[str, Any]]:
    return {x["sk"]: x for x in db().query(f"HELPFILE#{sub}") if x.get("expires_at", 0) > req.now}


def _public(line: dict[str, Any], live: int, here: dict[str, Any]) -> dict[str, Any]:
    role, text, code, cut, done = line["role"], line.get("text", ""), line.get("code", ""), bool(line.get("cut")), bool(line.get("done", True))
    if not done and line["sk"] != f"{live:013d}-1":  # its Lambda stopped half way
        done = True
        role, code, cut = ("help", code, True) if text else ("system", "failed", False)
    return {"key": line["sk"], "role": role, "text": text, "at": line["at"], "done": done, "ask": line.get("ask", ""),
            "links": model.links(text) if role == "help" else [],
            "status": "" if done else line.get("status", ""), "looking": "" if done else line.get("looking", ""),
            "files": [{**{k: f[k] for k in ("id", "name", "kind")}, "gone": f["id"] not in here} for f in line.get("files", [])],
            "about": line.get("about", ""), "spoken": bool(line.get("spoken")),
            "places": line.get("places", []), "sources": line.get("sources", []), "cut": cut, "code": code}


def get_state(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    now_ms, row = req.deps["now_ms"](), cases.setting("assistant")
    state = "off" if not model_id() else "switched-off" if row.get("on") is False else "on"
    on, problem = state == "on", ""
    if on and row.get("problem") and row.get("problemAt", 0) > now_ms - PROBLEM_FOR:
        state, problem = "not-ready", row["problem"]
    after = req.query("after")
    live = _live(sub, now_ms) if on else 0
    here = _file_rows(req, sub) if on else {}
    spent = _spent(now_ms) if on else 0
    return app.respond(200, {
        "state": state, "problem": problem, "model": model.model_name(model_id()) if on else "",
        "messages": [_public(x, live, here) for x in _lines(req, sub, after if KEY.fullmatch(after) else "")] if on else [],
        "busy": bool(live),
        "budget": {"limitUsd": _limit() // 1_000_000, "usedUsd": round(spent / 1e6, 2),
                   "full": on and _plain() <= _limit() < spent + _plain(),  # not even a short question fits
                   "resetsAt": (now_ms // 86_400_000 + 1) * 86_400_000},
        "limits": LIMITS, "voice": voice.view() if on else None, "version": guides.version()})


def _word(value: Any) -> str:
    return value if isinstance(value, str) and FIELD.fullmatch(value) else ""


def _sentence(value: Any, user: str) -> str:
    """Words from the page about an error: short, on one line, without secrets and addresses."""
    text = " ".join(str(value or "").split())[:500] if isinstance(value, (str, int)) else ""
    return places.hide_addresses(notify.redact(text), user)


def _failure(raw: Any, user: str) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    path = str(raw.get("path") or "").split("?")[0]
    found = {"shown": _sentence(raw.get("shown"), user), "server": _sentence(raw.get("server"), user),
             "method": raw.get("method") if raw.get("method") in ("GET", "POST", "PUT", "DELETE") else "",
             "path": path if re.fullmatch(r"/[A-Za-z0-9_./-]{0,200}", path) else "",
             "status": raw["status"] if type(raw.get("status")) is int and 0 <= raw["status"] <= 599 else 0,
             "ref": _word(raw.get("ref"))}
    return {k: v for k, v in found.items() if v}


def _about(req: desk_routes.Request, raw: Any) -> tuple[str, dict[str, Any]]:
    """(the words on the chip, what the model is told). Fields we do not know are dropped."""
    raw = raw if isinstance(raw, dict) else {}
    screen = raw.get("screen") if raw.get("screen") in places.SCREENS else ""
    if not screen:
        return "", {}
    told = {"screen": screen, **{k: v for k in ("item", "tab", "dialog", "place") if (v := _word(raw.get(k)))}}
    label, known = places.SCREENS[screen], places.place(told.get("place", ""))
    item = told.get("item", "")
    if known:
        label = known["label"]
    elif screen == "agents" and item:
        agent = req.deps["store"].get("AGENT", item)
        if agent:
            told["item"] = agent["name"]
            label += f", {agent['name']}"
    error = _failure(raw.get("error"), req.user)
    return label, {**told, **({"error": error} if error else {})}


def _prompt(req: desk_routes.Request, data: dict[str, Any], text: str, told: dict[str, Any], spoken: bool) -> str:
    """The exact words the model gets for this question. They are stored, so that later questions repeat them."""
    recent = data.get("recent") if isinstance(data.get("recent"), list) and told.get("error") else []
    context = {**told, **({"recentFailures": [f for x in recent[:10] if (f := _failure(x, req.user))]} if recent else {})}
    lines = [f"It is {datetime.fromtimestamp(req.now, timezone.utc):%Y-%m-%d %H:%M} UTC."]
    if context:
        lines.append("What the person has open:\n" + places.data("screen", json.dumps(context, ensure_ascii=False)))
    if spoken:
        language = voice.pick(str(data.get("language") or "")[:20])
        lines.append(f"{model.SPOKEN} The person chose to speak: {voice.LANGUAGES[language][0]}.")
    lines.append(f"The question:\n{text}" if text else "The person sent files without a question. Say what you see, and what they can do.")
    return "\n\n".join(lines)


def _chosen_files(ids: Any, here: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(ids, list) or len(ids) > FILES_IN_ONE or not all(isinstance(x, str) for x in ids):
        raise app.HttpError(400, "files: a list of ids")
    found = [here.get(x) for x in dict.fromkeys(ids)]
    if not all(x and x.get("ready") for x in found):
        raise Refusal(400, "A file is no longer here. Add it again.")
    return found  # type: ignore[return-value]


def _too_much(chosen: list[dict[str, Any]]) -> str:
    """Why these files do not fit in one question, or ''."""
    count = [x["kind"] for x in chosen].count
    if count(files.PICTURE) > LIMITS["pictures"]:
        return f"At most {LIMITS['pictures']} pictures fit in one message."
    if count(files.DOCUMENT) > LIMITS["documents"]:
        return f"At most {LIMITS['documents']} documents fit in one message."
    if sum(x["size"] for x in chosen) > LIMITS["totalBytes"]:
        return "These files are over 14 MB together. Remove one, or send them in two messages."
    if sum(x.get("pages", 0) for x in chosen) > files.PDF_PAGES_MOST:
        return f"These PDFs have over {files.PDF_PAGES_MOST} pages together. Send a smaller part."
    return ""


def _turns(lines: list[dict[str, Any]], before: int) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Earlier questions with a real answer, oldest first."""
    by_key = {x["sk"]: x for x in lines}
    found = []
    for line in lines:
        reply = by_key.get(line["sk"][:-1] + "1")
        if line["sk"].endswith("-0") and int(line["sk"][:13]) < before and reply and reply["role"] == "help" and reply.get("text"):
            found.append((line, reply))
    return found[-REMEMBERED:]


def send(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    data, now_ms = req.body(), req.deps["now_ms"]()
    _must_be_on()
    text = data.get("text", "")
    if not isinstance(text, str) or len(text) > LIMITS["text"]:
        raise app.HttpError(400, f"Write at most {LIMITS['text']} characters, or add the text as a file.")
    here = _file_rows(req, sub)
    chosen = _chosen_files(data.get("files") or [], here)
    text = notify.redact(text.strip())
    if not text and not chosen:
        raise app.HttpError(400, "Write a question or add a file first.")
    if too_much := _too_much(chosen):
        raise Refusal(413, too_much)
    spoken = data.get("spoken") is True
    about, told = _about(req, data.get("about"))
    prompt = _prompt(req, data, text, told, spoken)
    lines = _lines(req, sub)
    ask = data.get("ask") if isinstance(data.get("ask"), str) and ASK_ID.fullmatch(data["ask"]) else ""
    if ask and (old := next((x for x in lines if x.get("ask") == ask), None)):  # the answer to the first try was lost on its way
        return app.respond(202, {"key": old["sk"]})
    at = max(now_ms, *(int(x["sk"][:13]) + 1 for x in lines), 0)
    turns = _turns(lines, at)
    size = model.system_tokens() + files.text_tokens(prompt) + sum(x["tokens"] for x in chosen) + sum(
        files.text_tokens(q["prompt"] + a["text"]) for q, a in turns)
    # The pages of a PDF are guessed high, so they do not count here. AWS refuses one that is too long after all.
    if size - sum(x["tokens"] for x in chosen if x.get("pages")) > model.WINDOW:
        raise Refusal(413, SAID["length"])
    least = model.question(model_id(), size)
    if _spent(now_ms) + least > _limit():  # before the price is shown: nobody says yes to what is refused then
        raise _no_money(least, now_ms)
    price = model.reading(model_id(), sum(x["tokens"] for x in chosen))
    if price > ASK_OVER and data.get("confirm") is not True:
        raise Refusal(409, f"Reading these files costs about {price / 1e6:.2f} USD of today's {_limit() // 1_000_000} USD.",
                      code="confirm", usd=round(price / 1e6, 2))
    earlier = _earlier_files(turns, chosen, here)
    # Files of the questions before come along while they fit in what is left and in what the model can read; the question itself always comes first.
    left = _limit() - _used(now_ms)
    while earlier and ((total := size + sum(x["tokens"] for x in earlier)) > model.WINDOW or model.question(model_id(), total) > left):
        earlier.pop()
    booked = model.question(model_id(), size + sum(x["tokens"] for x in earlier))
    expires = now_ms // 1000 + KEEP_LINES
    pk = f"HELP#{sub}"
    _start(sub, now_ms, at, booked, [
        {"put": {"pk": pk, "sk": f"{at:013d}-0", "role": "person", "text": text, "prompt": prompt, "about": about, "spoken": spoken, "at": now_ms, "ask": ask,
                 "files": [{"id": x["sk"], "name": x["name"], "kind": x["kind"]} for x in chosen], "earlier": [x["sk"] for x in earlier],
                 "size": size + sum(x["tokens"] for x in earlier), "booked": booked, "bookedOn": _count_key(now_ms), "expires_at": expires}},
        {"put": {"pk": pk, "sk": f"{at:013d}-1", "role": "help", "text": "", "status": "thinking", "done": False, "spoken": spoken,
                 "at": now_ms, "expires_at": expires}},
        *({"update": (f"HELPFILE#{sub}", x["sk"]), "set": {"sentAt": now_ms}, "if": [("ready", "=", True)]} for x in chosen)])
    try:
        req.deps["invoke"]({"crew_task": "assistant", "sub": sub, "user": req.user, "at": at})
    except Exception:
        # Lost on its way back, it may have started all the same: then it is answered and settled over there.
        if not db().transact([{"delete": (pk, f"{at:013d}-0"), "if": [("begun", "missing")]}, {"delete": (pk, f"{at:013d}-1")},
                              {"update": ("COUNT", _count_key(now_ms)), "add": {"n": -booked}}]):
            return app.respond(202, {"key": f"{at:013d}-0"})
        _release(sub, at)
        raise
    return app.respond(202, {"key": f"{at:013d}-0"})


def _earlier_files(turns: list[tuple[dict[str, Any], dict[str, Any]]], chosen: list[dict[str, Any]], here: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Files of the two questions before that are still here and fit next to the new ones; the newest first."""
    found: list[dict[str, Any]] = []
    for question, _ in reversed(turns[-FILES_FROM:]):
        for f in question.get("files", []):
            row = here.get(f["id"])
            if row and row.get("ready") and row not in chosen and row not in found and not _too_much([*chosen, *found, row]):
                found.append(row)
    return found


def _start(sub: str, now_ms: int, at: int, booked: int, writes: list[dict[str, Any]]) -> None:
    """Take the person's turn, one of the three places and the money, and store the question: all of it or nothing."""
    if booked > _limit():
        raise _no_money(booked, now_ms)
    free = now_ms - STALE_MS
    for _ in range(6):
        if _live(sub, now_ms):
            raise Refusal(409, "Help is still answering your last question.", code="answering")
        if _used(now_ms) + booked > _limit():
            raise _no_money(booked, now_ms)
        slot = next((s for s in SLOTS if (db().get("HELPSTATE", s) or {}).get("busyAt", 0) <= free), None)
        if not slot:
            raise Refusal(429, "Help is answering others. Your question is sent as soon as it can.", code="queue")
        if db().transact([
                {"update": ("HELPSTATE", sub), "set": {"answering": at, "stop": 0, "expires_at": now_ms // 1000 + KEEP_LINES}, "if": [("answering", "<=?", free)]},
                {"update": ("HELPSTATE", slot), "set": {"busyAt": at, "sub": sub, "held": booked, "heldOn": _count_key(now_ms)}, "if": [("busyAt", "<=?", free)]},
                _booking(booked, now_ms), *writes]):
            return
    raise cases.Busy("the question could not be stored")


def _slot_of(sub: str, at: int) -> str:
    return next((x["sk"] for x in db().query("HELPSTATE", "slot-") if x.get("busyAt") == at and x.get("sub") == sub), "")


def _free_turn(sub: str, at: int) -> None:
    """The person can ask again. The place in the team and its money stay taken."""
    db().transact([{"update": ("HELPSTATE", sub), "set": {"answering": 0, "stop": 0}, "if": [("answering", "=", at)]}])


def _release(sub: str, at: int) -> None:
    _free_turn(sub, at)
    if slot := _slot_of(sub, at):
        db().transact([{"update": ("HELPSTATE", slot), "set": {"busyAt": 0, "sub": "", "held": 0}, "if": [("busyAt", "=", at), ("sub", "=", sub)]}])


def stop(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    live = _live(sub, req.deps["now_ms"]())
    if live:
        db().transact([{"update": ("HELPSTATE", sub), "set": {"stop": live}, "if": [("answering", "=", live)]}])
    return app.respond(200, {})


def forget(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    now_ms = req.deps["now_ms"]()
    if not db().transact([{"update": ("HELPSTATE", sub), "set": {"answering": now_ms, "stop": 0, "expires_at": now_ms // 1000 + KEEP_LINES},
                           "if": [("answering", "<=?", now_ms - STALE_MS)]}]):
        raise Refusal(409, "Help is still answering. Press Stop first.", code="answering")
    try:
        req.deps["store"].delete_all(f"HELP#{sub}")
        for row in db().query(f"HELPFILE#{sub}"):
            _delete_file(req, sub, row)
    finally:
        _release(sub, now_ms)
    return app.respond(200, {})


def switch(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    on = desk_routes._flag(req.body(), "on")
    if (cases.setting("assistant").get("on") is not False) != on:
        cases.save("SETTING", "assistant", {"on": on, "by": req.user, "at": req.now}, req.user, f"Help for everybody {'on' if on else 'off'}")
    return app.respond(200, {"on": on})


def _must_be_on() -> None:
    if cases.setting("assistant").get("on") is False:
        raise Refusal(409, "Help is switched off. Somebody can switch it on in Setup.")


# --- the guide, without the model ----------------------------------------------------------------

def guide_list(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    rows = []
    for line in guides.parts()["in-the-crew-room"]["markdown"].split("\n"):
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if len(cells) == 3 and line.startswith("|") and not re.fullmatch(r":?-+:?", cells[0]):
            rows.append(dict(zip(("see", "means", "do"), cells)))
    return app.respond(200, {"parts": [{"id": k, "title": v["title"]} for k, v in guides.parts().items()], "errors": rows[1:]})  # without its heading


def guide_part(req: desk_routes.Request, sub: str, part_id: str) -> dict[str, Any]:
    part = guides.parts().get(part_id)
    if not part:
        raise app.HttpError(404, "This part is not in the guide.")
    return app.respond(200, {"title": part["title"], "markdown": part["markdown"]})


# --- files ---------------------------------------------------------------------------------------

SAID = {
    "password": "This file has a password. Save a copy without it and add that.",
    "heic": "This picture format can't be read. Take a screenshot of it and add that.",
    "folder": "Add the files in it, not the folder.",
    "program": "This kind of file can't be added. Send a picture, a PDF or a text file.",
    "unreadable": "This file can't be read. Open it, save it again and add the new one.",
    "length": f"This is more than Help can read at once, like a PDF of over {files.PDF_PAGES_MOST} pages. Send a smaller part of it.",
    "big": "This file is over 4.5 MB. Send a smaller part of it, or a picture of the page.",
}


def _object(sub: str, name: str) -> dict[str, str]:
    owner = os.environ.get("ACCOUNT_ID", "")
    return {"Bucket": os.environ["ASSISTANT_BUCKET"], "Key": f"{sub}/{name}", **({"ExpectedBucketOwner": owner} if owner else {})}


def _expected(row: dict[str, Any], n: int) -> int:
    part = LIMITS["partBytes"]
    return part if n < row["parts"] - 1 else row["size"] - part * (row["parts"] - 1)


def add_file(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    _must_be_on()
    data = req.body()
    name = re.sub(r"[\x00-\x1f\x7f]", "", str(data.get("name") or "")).replace("\\", "/").rsplit("/", 1)[-1].strip()[:200] or "File"
    size, kind = data.get("size"), str(data.get("type") or "")[:100]
    if type(size) is not int or size < 1:
        raise app.HttpError(400, "This file is empty.")
    if problem := files.name_problem(name):
        raise Refusal(400, SAID[problem], code=problem)
    if size > LIMITS["pictureBytes" if files.looks_like_picture(name, kind) else "documentBytes"]:
        raise app.HttpError(413, SAID["big"])
    if sum(not x.get("sentAt") for x in _file_rows(req, sub).values()) >= FILES_WAITING:
        raise app.HttpError(429, f"{FILES_WAITING} files are waiting. Remove some, or send them first.")
    file_id, parts = uuid.uuid4().hex, math.ceil(size / LIMITS["partBytes"])
    db().transact([{"put": {"pk": f"HELPFILE#{sub}", "sk": file_id, "name": name, "size": size, "parts": parts, "ready": False,
                            "at": req.now, "expires_at": req.now + KEEP_FILES}}])
    return app.respond(201, {"id": file_id, "parts": parts})


def _row(req: desk_routes.Request, sub: str, file_id: str) -> dict[str, Any]:
    row = db().get(f"HELPFILE#{sub}", file_id)
    if not row or row.get("expires_at", 0) <= req.now:
        raise Refusal(404, "This file is no longer here. Add it again.")
    return row


def put_part(req: desk_routes.Request, sub: str, file_id: str, number: str) -> dict[str, Any]:
    row, n = _row(req, sub, file_id), int(number)
    if row["ready"]:  # the answer to the last part was lost, and the page sends it again
        return app.respond(200, {"done": True, "kind": row["kind"], "long": row["long"]})
    raw = app._raw_body(req.event, PART_BODY)
    if n >= row["parts"] or len(raw) != _expected(row, n):
        raise app.HttpError(400, "This part of the file has the wrong size. Add the file again.")
    s3 = req.deps["help_files"]()
    if row["parts"] > 1:
        s3.put_object(**_object(sub, f"{file_id}.{n}"), Body=raw)
        if not db().transact([{"update": (row["pk"], file_id), "add": {"got": {str(n)}}, "if": [("ready", "=", False)]}]):
            raise Refusal(404, "This file is no longer here. Add it again.")
        if len(_row(req, sub, file_id).get("got", ())) < row["parts"]:
            return app.respond(200, {"done": False, "kind": "", "long": False})
        raw = b"".join(raw if m == n else s3.get_object(**_object(sub, f"{file_id}.{m}"))["Body"].read() for m in range(row["parts"]))
    try:
        found = files.check(row["name"], raw)
        if found.kind == files.PICTURE and len(raw) > LIMITS["pictureBytes"]:
            raise files.BadFile("big")
    except files.BadFile as exc:
        _delete_file(req, sub, row)
        if exc.code == "big":
            raise app.HttpError(413, SAID["big"]) from None
        raise Refusal(415, SAID[exc.code], code=exc.code) from None
    s3.put_object(**_object(sub, file_id), Body=found.data)
    ready = {"ready": True, "kind": found.kind, "format": found.format, "size": len(found.data), "tokens": found.tokens, "pages": found.pages, "long": found.long}
    if not db().transact([{"update": (row["pk"], file_id), "set": ready, "if": [("ready", "=", False)]}]) and not (db().get(row["pk"], file_id) or {}).get("ready"):
        s3.delete_object(**_object(sub, file_id))  # removed meanwhile
        raise Refusal(404, "This file is no longer here. Add it again.")
    if row["parts"] > 1:
        _delete_objects(req, sub, [f"{file_id}.{m}" for m in range(row["parts"])])
    return app.respond(200, {"done": True, "kind": found.kind, "long": found.long})


def _delete_objects(req: desk_routes.Request, sub: str, names: list[str]) -> None:
    for name in names:
        try:
            req.deps["help_files"]().delete_object(**_object(sub, name))
        except Exception as exc:  # noqa: BLE001 - without its record nobody can use it, and the bucket deletes it by itself
            _log("deleting a file", exc)


def _delete_file(req: desk_routes.Request, sub: str, row: dict[str, Any]) -> None:
    db().transact([{"delete": (row["pk"], row["sk"])}])
    _delete_objects(req, sub, [row["sk"], *(f"{row['sk']}.{m}" for m in range(row["parts"]) if row["parts"] > 1)])


def remove_file(req: desk_routes.Request, sub: str, file_id: str) -> dict[str, Any]:
    _delete_file(req, sub, _row(req, sub, file_id))
    return app.respond(200, {})


# --- voice ---------------------------------------------------------------------------------------

def _must_have_voice() -> None:
    if not voice.region():
        raise app.HttpError(404, "Voice is not turned on here.")
    _must_be_on()


def _language(data: dict[str, Any]) -> str:
    return voice.pick(str(data.get("language") or "")[:20])


def listen(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    _must_have_voice()
    language, now_ms = _language(req.body()), req.deps["now_ms"]()
    pk = f"HELPTALK#{sub}"
    talks = db().query(pk)
    for row in talks:  # a new address closes the older one: a closed tab must not lock the person out
        _end_listening(row, now_ms)
    if sum(row["at"] > now_ms - 3_600_000 for row in talks) >= LISTENS_MOST:
        raise Refusal(429, "Voice was started very often in the last hour. Try again later, or type.", code="busy")
    purse, booked = Purse(now_ms), voice.listen_cost(voice.LISTEN_SECONDS)
    if not purse.book(booked):
        raise _no_money(booked, now_ms)
    talk = uuid.uuid4().hex
    try:
        url = voice.listen_address(language, req.deps["help_credentials"]())
        db().transact([{"put": {"pk": pk, "sk": talk, "at": now_ms, "ended": 0, "booked": booked, "bookedOn": purse.day, "expires_at": req.now + KEEP_TALKS}}])
    except Exception:
        purse.settle(0)
        raise
    return app.respond(200, {"id": talk, "url": url, "sampleRate": voice.SAMPLE_RATE, "expiresAt": now_ms + voice.ADDRESS_SECONDS * 1000,
                             "maxSeconds": voice.LISTEN_SECONDS})


def _end_listening(row: dict[str, Any], now_ms: int) -> None:
    """Give back the seconds that were not used, by our own clock, once. The page says when it stopped, and nothing here
    can close the stream at AWS, so the time in which the address could still be opened is never given back."""
    if row["ended"]:
        return
    spent = min(row["booked"], voice.listen_cost(max(voice.ADDRESS_SECONDS, (now_ms - row["at"]) / 1000)))
    back = [{"update": ("COUNT", row["bookedOn"]), "add": {"n": spent - row["booked"]}}] if spent != row["booked"] else []
    db().transact([{"update": (row["pk"], row["sk"]), "set": {"ended": now_ms}, "if": [("ended", "=", 0)]}, *back])
    if row["bookedOn"] == _count_key(now_ms):
        Purse(now_ms).settle(0)  # nothing more to count, but listening can be what used most of today's money


def end_listening(req: desk_routes.Request, sub: str, talk: str) -> dict[str, Any]:
    row = db().get(f"HELPTALK#{sub}", talk)
    if not row:
        raise app.HttpError(404, "There is no such session.")
    _end_listening(row, req.deps["now_ms"]())
    return app.respond(200, {})


def clean(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    """The dictated text without sounds and repeats. Whatever goes wrong, the person's own words come back."""
    _must_have_voice()
    text = req.body().get("text")
    if not isinstance(text, str) or len(text) > voice.CLEAN_MOST:
        raise app.HttpError(400, f"text: at most {voice.CLEAN_MOST} characters")
    result = text
    try:
        if text.strip():
            result = _cleaned(req, text)
    except Exception as exc:  # noqa: BLE001 - see above
        _log("cleaning", exc)
    return app.respond(200, {"text": result, "changed": result != text})


def _cleaned(req: desk_routes.Request, text: str) -> str:
    ident, purse = clean_model_id(), Purse(req.deps["now_ms"]())
    booked = voice.clean_estimate(ident, text)
    if not purse.book(booked):
        return text
    spent = booked
    try:
        said = notify.redact(text)
        if said != text:  # a secret was dictated: it does not go to the model
            spent = 0
            return text
        try:
            reply = req.deps["help_quick"]().converse(**voice.clean_request(ident, text))
        except ClientError:
            spent = 0  # refused, so not billed; after a timeout the booking stays
            raise
        spent = model.cost(ident, model.counts(reply["usage"]))
        if reply["stopReason"] != "end_turn":
            return text
        store = req.deps["store"]
        names = {x["name"] for kind in ("AGENT", "REPO") for x in store.list(kind)}
        return voice.cleaned(text, "".join(part.get("text", "") for part in reply["output"]["message"]["content"]), names)
    finally:
        purse.settle(spent)


def speech(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    _must_have_voice()
    data = req.body()
    text = data.get("text")
    if not isinstance(text, str) or len(text) > voice.SPEECH_MOST:
        raise app.HttpError(400, f"text: at most {voice.SPEECH_MOST} characters")
    text = voice.sayable(notify.redact(text))
    if not text:
        raise app.HttpError(400, "There is nothing to say.")
    sound = _speak(req.deps, text, _language(data))
    return {"statusCode": 200, "headers": {"Content-Type": "audio/mpeg", "Cache-Control": "no-store", **app.security_headers()},
            "body": base64.b64encode(sound).decode(), "isBase64Encoded": True}


def _speak(deps: dict[str, Any], text: str, language: str) -> bytes:
    purse, price = Purse(deps["now_ms"]()), len(text) * voice.SPEECH_USD
    if not purse.book(price):
        raise _no_money(price, deps["now_ms"]())
    try:
        return deps["help_speech"]().synthesize_speech(**voice.speech_request(text, language))["AudioStream"].read()
    except ClientError:
        price = 0
        raise
    finally:
        purse.settle(price)


# --- writing the answer (in the background) --------------------------------------------------------

class _Writer:
    """Puts the growing answer in the table about once a second, and sees there if the person pressed Stop."""

    def __init__(self, sub: str, at: int, every: float, clock: Callable[[], float] = time.monotonic):
        self.sub, self.at, self.every, self.clock = sub, at, every, clock
        self.last, self.shown = 0.0, ("", "thinking", "")

    def show(self, text: str, status: str, looking: str) -> bool:
        now = self.clock()
        if now - self.last < self.every and (status, looking) == self.shown[1:]:
            return True
        self.last = now
        state = db().get("HELPSTATE", self.sub) or {}
        if state.get("answering") != self.at or state.get("stop") == self.at:
            return False
        new = (model.tidy(text, done=False)[0], status, looking)
        if new != self.shown:
            self.shown = new
            self.write({"text": new[0], "status": status, "looking": looking})
        return True

    def write(self, fields: dict[str, Any]) -> None:
        db().transact([{"update": (f"HELP#{self.sub}", f"{self.at:013d}-1"), "set": fields, "if": [("pk", "exists")]}])


def _blocks(req: desk_routes.Request, sub: str, wanted: list[dict[str, Any]], here: dict[str, dict[str, Any]], number: dict[str, int]) -> list[dict[str, Any]]:
    """The parts of a message for these files. AWS advises names that say nothing, so the person's names stay here."""
    out: list[dict[str, Any]] = []
    for f in wanted:
        row = here.get(f["id"])
        content = _content(req, sub, f["id"]) if row and row.get("ready") else None
        if content is None:
            out.append({"text": f"[{f['kind'].capitalize()} no longer here]"})
            continue
        number[f["kind"]] = number.get(f["kind"], 0) + 1
        if f["kind"] == files.PICTURE:
            out.append({"image": {"format": row["format"], "source": {"bytes": content}}})
        elif f["kind"] == files.DOCUMENT:
            out.append({"document": {"format": row["format"], "name": f"Document {number[f['kind']]}", "source": {"bytes": content}}})
        else:
            out.append({"text": places.data(f"text file {number[f['kind']]}", content.decode())})
    return out


def _content(req: desk_routes.Request, sub: str, file_id: str) -> bytes | None:
    try:
        return req.deps["help_files"]().get_object(**_object(sub, file_id))["Body"].read()
    except ClientError as exc:
        if model.aws_code(exc) not in ("AccessDenied", "NoSuchKey"):  # both mean gone: the app may not list the bucket
            raise
        return None


def conversation(req: desk_routes.Request, sub: str, question: dict[str, Any]) -> list[dict[str, Any]]:
    """What is sent: earlier questions word for word with their answers, then the new one with its files. Old thinking
    and old lookups are left out."""
    here, number, messages = _file_rows(req, sub), {}, []
    for old, reply in _turns(_lines(req, sub), int(question["sk"][:13])):
        again = [f for f in old.get("files", []) if f["id"] in question.get("earlier", [])]
        shown = [{"text": f"[{f['kind'].capitalize()} shown earlier]"} for f in old.get("files", []) if f not in again]
        messages += [{"role": "user", "content": [*_blocks(req, sub, again, here, number), *shown, {"text": old["prompt"]}]},
                     {"role": "assistant", "content": [{"text": reply["text"]}]}]
    return [*messages, {"role": "user", "content": [*_blocks(req, sub, question.get("files", []), here, number), {"text": question["prompt"]},
                                                    {"cachePoint": {"type": "default"}}]}]


def task(deps: dict[str, Any], event: dict[str, Any]) -> None:
    """Answer one question. Every end writes the line, settles the money and gives the places back."""
    sub, at = event["sub"], int(event["at"])
    question = db().get(f"HELP#{sub}", f"{at:013d}-0")
    if not question or (db().get("HELPSTATE", sub) or {}).get("answering") != at:
        return
    # AWS can deliver an event twice. Only the first one answers, pays and gives back.
    if not db().transact([{"update": (question["pk"], question["sk"]), "set": {"begun": deps["now_ms"]()}, "if": [("pk", "exists"), ("begun", "missing")]}]):
        return
    req = desk_routes.Request({}, event["user"], deps)
    writer = _Writer(sub, at, 0.5 if question.get("spoken") else 1.0)
    purse, result = Purse(deps["now_ms"](), question["booked"], question["bookedOn"], at, _slot_of(sub, at)), model.Answer(code="failed")

    def look(what: str, item: str) -> tuple[bool, str]:
        try:
            return places.look(req, what, item)
        except Exception as exc:  # noqa: BLE001 - one lookup that breaks is no reason to give no answer
            _log("looking", exc)
            return False, json.dumps({"error": "This could not be read just now."})

    def let_go(text: str) -> None:
        try:
            writer.write(_ending(model.Answer(text=text, code="stopped")))
            _free_turn(sub, at)
        except Exception as exc:  # noqa: BLE001 - both are done again at the end
            _log("stopping", exc)

    try:
        result = model.answer(deps["help_model"](), model_id(), conversation(req, sub, question), question["size"], spoken=bool(question.get("spoken")),
                              look=look, show=writer.show, afford=purse.book, let_go=let_go)
        if result.error:
            _log("answer", result.error)
    except Exception as exc:  # noqa: BLE001 - the person has to see that it failed
        _log("answer", exc)
    finally:
        try:
            _finish(writer, result)
        finally:
            try:
                purse.settle(result.usd)
            finally:
                _release(sub, at)
    if result.problem or result.code in ("", "stopped", "refused"):
        _problem(result.problem, deps["now_ms"]())


def _ending(result: model.Answer) -> dict[str, Any]:
    text, seen, sources = model.tidy(result.text)
    return {"role": "help" if text else "system", "text": text, "status": "", "looking": "", "places": seen, "sources": sources, "done": True,
            "cut": result.cut, "code": result.code or ("" if text else "failed"), "tokens": result.tokens, "usdMicro": result.usd}


def _finish(writer: _Writer, result: model.Answer) -> None:
    writer.write(_ending(result))
    LOG.info("help answered: %s, %s lookups, tokens %s, %.4f USD, first word after %s ms, reference %s", result.code or "well", result.looks,
             json.dumps(result.tokens), result.usd / 1e6, result.first_ms, app.reference() or "-")


# --- does it work? -------------------------------------------------------------------------------

CHECKS = ("text", "guide", "picture", "pdf", "docx", "xlsx", "clean", "speech")


def check(deps: dict[str, Any], case: str = "text") -> dict[str, Any]:
    """One small call with the app's own rights, counted in the daily limit. For the Setup screen and the pilot,
    whose log is public: only pass or fail, codes, token counts and times come back."""
    started, now_ms = time.monotonic(), deps["now_ms"]()
    answer: dict[str, Any] = {"case": case, "ok": False, "code": "", "awsCode": "", "tokens": {}, "usdMicro": 0, "firstMs": 0, "ms": 0}
    try:
        if case not in CHECKS or not model_id() or case == "speech" and not voice.region():
            answer["code"] = "failed"
        elif case == "speech":
            answer["ok"] = bool(_speak(deps, "This is a test.", "en-US"))
        elif case == "clean":
            req = desk_routes.Request({}, "", deps)
            answer["ok"] = _cleaned(req, "um I I want to to pause") == "I want to pause"
        else:
            _check_model(deps, case, answer, now_ms)
    except Refusal as exc:
        answer["code"] = exc.body.get("code", "failed")
    except Exception as exc:  # noqa: BLE001
        _log("check", exc)
        answer.update(code=model.why(exc)[0], awsCode=model.aws_code(exc))
    answer["ms"] = int((time.monotonic() - started) * 1000)
    return answer


def _check_model(deps: dict[str, Any], case: str, answer: dict[str, Any], now_ms: int) -> None:
    content: list[dict[str, Any]] = [{"text": "Reply with one word: ready"}]
    size = 200
    if case not in ("text", "guide"):
        sample = files.check(f"sample.{case}", files.sample(case))
        size += sample.tokens
        kind = "image" if sample.kind == files.PICTURE else "document"
        content.insert(0, {kind: {"format": sample.format, **({"name": "Document 1"} if kind == "document" else {}), "source": {"bytes": sample.data}}})
    ask = model.request(model_id(), [{"role": "user", "content": content}], "low")
    if case == "guide":
        size += model.system_tokens()
    else:
        ask = {k: v for k, v in ask.items() if k not in ("system", "toolConfig")}
    ask["inferenceConfig"] = {"maxTokens": 1_000}
    purse, price = Purse(now_ms), model.estimate(model_id(), size, 1_000)
    if not purse.book(price):
        raise _no_money(price, now_ms)
    result = model.Answer()
    try:
        call = model._one_call(deps["help_model"](), ask, size, model_id(), result, lambda call: None)
        answer["ok"] = bool(call.text().strip())
        _problem("", now_ms)
    except Exception as exc:  # noqa: BLE001 - its code is the answer
        _log("check", exc)
        code, problem = model.why(exc)
        answer.update(code=code, awsCode=model.aws_code(exc))
        if problem:
            _problem(problem, now_ms)
    finally:
        purse.settle(result.usd)
        answer.update(tokens=result.tokens, usdMicro=result.usd)


def check_route(req: desk_routes.Request, sub: str) -> dict[str, Any]:
    found = check(req.deps)
    if found["code"] == "budget":
        raise Refusal(429, f"Help has reached today's limit of {_limit() // 1_000_000} USD.", code="budget")
    if found["code"] == "queue":
        raise Refusal(429, "Help is answering others. Try again in a minute.", code="queue")
    return app.respond(200, {"ok": found["ok"], "code": found["code"]})


# --- routes ----------------------------------------------------------------------------------------

_ID = r"([0-9a-f]{32})"
ROUTES: list[tuple[str, dict[str, Callable[..., dict[str, Any]]]]] = [
    (r"/api/assistant", {"GET": get_state}),
    (r"/api/assistant/messages", {"POST": send, "DELETE": forget}),
    (r"/api/assistant/stop", {"POST": stop}),
    (r"/api/assistant/switch", {"PUT": switch}),
    (r"/api/assistant/check", {"POST": check_route}),
    (r"/api/assistant/guide", {"GET": guide_list}),
    (r"/api/assistant/guide/([a-z0-9-]{1,200})", {"GET": guide_part}),
    (r"/api/assistant/files", {"POST": add_file}),
    (rf"/api/assistant/files/{_ID}/(\d{{1,3}})", {"PUT": put_part}),
    (rf"/api/assistant/files/{_ID}", {"DELETE": remove_file}),
    (r"/api/assistant/listen", {"POST": listen}),
    (rf"/api/assistant/listen/{_ID}/end", {"POST": end_listening}),
    (r"/api/assistant/clean", {"POST": clean}),
    (r"/api/assistant/speech", {"POST": speech}),
]


def route(method: str, path: str, event: dict[str, Any], user: str, deps: dict[str, Any]) -> dict[str, Any] | None:
    """The answer, or None when this path is not Help's. It answers its own unexpected errors, so that app.answered()
    never logs one of them with its text."""
    if path != "/api/assistant" and not path.startswith("/api/assistant/"):
        return None
    try:
        for pattern, methods in ROUTES:
            match = re.fullmatch(pattern, path)
            if not match:
                continue
            if method not in methods:
                raise app.HttpError(405, "method not allowed")
            if not model_id() and methods[method] is not get_state:
                raise app.HttpError(404, OFF)
            headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
            return methods[method](desk_routes.Request(event, user, deps), auth.subject(headers.get("authorization")), *match.groups())
        raise app.HttpError(404, "not found")
    except Refusal as exc:
        return app.respond(exc.status, exc.body)
    except app.HttpError as exc:
        return app.respond(exc.status, {"error": exc.message})
    except auth.Unauthorized:
        return app.respond(401, {"error": "sign in again"})
    except cases.Busy:
        return app.respond(503, {"error": "Others are changing this right now. Try again in a moment."})
    except Exception as exc:  # noqa: BLE001 - see above
        _log(f"{method} {re.sub(r'/[0-9a-f]{32}', '/<id>', path)[:60]}", exc)
        return app.respond(500, {"error": "something broke on our side; it has been logged", "ref": app.reference()})
