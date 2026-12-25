"""Which models an agent can use: the list of Amazon Bedrock, the check of one model, and its state.

The list joins AWS's models with its inference profiles and offers one route for each: in this Region,
else inside one part of the world, else worldwide (only with MODELS_ALLOW_GLOBAL). models.json adds
what AWS's list does not say. Bedrock does not say whether a model can use tools, so check() asks the
model to call a harmless one. Nothing here moves an agent to another model: a person chooses.

SETTING / models   the list, as build() makes it
MODEL / <id>       the last check, the failures in a row, and whether the model is stopped
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from botocore.exceptions import BotoCoreError, ClientError, ConnectionError, HTTPClientError

from . import cases, notify
from .table import Op, db

LOG = logging.getLogger(__name__)

# What people see: the sentence, and the one thing to do. The page never makes its own.
TEXTS: dict[str, tuple[str, str]] = {
    "needs-permissions": ("Your AWS administrator must update the permissions.",
        "Ask your AWS administrator to run the bootstrap again, then press Check again."),
    "needs-admin": ("Your AWS administrator must turn this model on once.",
        "Your AWS administrator opens the model in the Amazon Bedrock playground and sends it one message. Then press Check again."),
    "starting": ("AWS is turning this model on.",
        "This can take 15 minutes. Then press Check again."),
    "needs-form": ("AWS wants a short form before this model can be used.",
        "Your AWS administrator fills it in on the model's page in Amazon Bedrock, then press Check again."),
    "needs-review": ("The model's maker requires that AWS may keep what is sent for up to 30 days, and people at AWS may read some of it.",
        "Your AWS administrator decides this in Amazon Bedrock. The app never does it."),
    "ask-aws": ("AWS does not let this account use the model yet.",
        "Your AWS administrator asks AWS for access."),
    "not-here": ("AWS does not offer this model in this Region.",
        "Choose another model."),
    "gone": ("This model is no longer offered.",
        "Choose another model."),
    "no-tools": ("This model cannot use the tools an agent needs.",
        "Choose another model."),
    "busy": ("The model is busy.",
        "Try again in a few minutes."),
    "too-slow": ("The model took too long.",
        "Try again, or ask a smaller question."),
    "used-up": ("The model used up its limit for one answer.",
        "Ask a smaller question."),
    "day-limit": ("The limit for models today is reached.",
        "It starts again at midnight UTC. Your AWS administrator can change MODEL_TOKENS_PER_DAY."),
    "refused": ("The model did not want to answer this.",
        "Ask in another way."),
    "no-answer": ("The model did not answer.",
        "Try again."),
    "failed": ("Something went wrong while asking the model.",
        "Try again."),
    "paused": ("The agent is paused.",
        "Turn the agent on again in Setup."),
    "stopped": ("This model is stopped, because it did not work.",
        "Press Check again, or choose another model."),
    "not-set": ("This agent has no model of its own.",
        "AWS chooses its model."),
    "off": ("Models are switched off.",
        "Your AWS administrator can turn them on."),
}
# One of these in a chat or a draft stops the model at once; in a check it becomes the status itself.
LASTING = frozenset({
    "needs-permissions", "needs-admin", "needs-form", "needs-review", "ask-aws", "not-here", "gone", "no-tools"})
IN_A_ROW = frozenset({"busy", "too-slow", "no-answer", "failed"})  # so many of these stop it as well
FAILURES_IN_A_ROW = 3

NO_TEST = {"ok": False, "version": ""}
WHY_NOT = {
    "region": "Not offered in this Region.",
    "global": "Only with worldwide processing, which is switched off.",
    "legacy": "AWS is retiring this model.",
    "meta": "AWS is retiring these models and does not let new customers start.",
}
AREAS = {"eu-": "the EU", "us-": "the US", "ca-": "Canada", "ap-": "Asia Pacific", "sa-": "South America",
         "me-": "the Middle East", "af-": "Africa", "il-": "Israel", "mx-": "Mexico"}
EU = {"eu-central-1", "eu-north-1", "eu-south-1", "eu-south-2", "eu-west-1", "eu-west-3"}

GOOD_FOR_MS = 7 * 24 * 3600 * 1000
CHECKING_MS = 90 * 1000
REFRESHING_MS = 120 * 1000

PING = {
    "name": "ping",
    "description": "Answers pong. It changes nothing.",
    "inputSchema": {"json": {"type": "object", "additionalProperties": False, "required": ["word"],
                             "properties": {"word": {"type": "string"}}}},
}
PING_TEXT = "Call the tool named ping with the word ok."
PING_TOKENS = 4000  # reasoning counts too
PING_TRIES = 2
PING_SECONDS = 60
_sleep = time.sleep

# AWS's words for a question that is longer than the model can hold. Asking for too long an answer is our own fault,
# and a smaller question does not help: that stays "failed", so that it stops the model and people hear of it.
_TOO_LONG = re.compile(r"\b(input|prompt|request|conversation)( is| are)? too (long|large)|maximum context"
                       r"|context (length|window|limit)|maximum (number of )?input tokens|too many (input )?tokens", re.IGNORECASE)
_DENIED = {"AccessDeniedException", "AccessDenied"}  # STS writes it without the ending
_BUSY = {"ThrottlingException", "ServiceUnavailableException", "ModelNotReadyException", "ModelTimeoutException",
         "InternalServerException", "ModelErrorException"}


def enabled() -> bool:
    """Is the choice of a model switched on (for the crew room and the fixer)?"""
    return bool(os.environ.get("MODEL_FUNCTION_NAME"))


def text_of(code: str) -> tuple[str, str]:
    """(sentence, step) of a code."""
    return TEXTS.get(code, TEXTS["failed"]) if code else ("", "")


# --- the catalogue -----------------------------------------------------------------------------

@functools.cache
def catalogue() -> dict[str, Any]:
    return json.loads(Path(__file__).with_name("models.json").read_text(encoding="utf-8"))


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9.]+", " ", name.lower()).strip()


def _fits(name: str, match: str) -> bool:
    """match is the whole name or its beginning. AWS writes both 'Nova Pro' and 'Amazon Nova Pro', and so for NVIDIA."""
    return any(f"{n} ".startswith(f"{match} ") for n in (_plain(name), re.sub(r"^(amazon|nvidia) ", "", _plain(name))))


def entry(name: str) -> dict[str, Any]:
    """What we know about the model with this name; the same fields for a model we do not know."""
    found = [m for m in catalogue()["models"] if _fits(name, m["match"])]
    return max(found, key=lambda m: len(m["match"])) if found else {
        "match": "", "name": "", "company": "", "sentence": "", "outfit": 0, "cachePoint": False, "review": False,
        "context": 32_000, "maxOutput": 4_000,  # careful: the least of the models that take tools
        "input": None, "output": None, "priceSource": "", "investigates": {**NO_TEST, "faults": 0}, "fixes": {**NO_TEST, "drafts": 0}}


def most_out(known: dict[str, Any], wanted: int) -> int:
    """How many tokens of answer to ask for: not more than the model can give, and room for the question stays."""
    return min(wanted, known["maxOutput"], known["context"] // 4)


def figure(company: str) -> str:
    """The figure that stands for a company."""
    key = re.sub(r"[^a-z0-9]", "", company.lower())
    found = [c for c in catalogue()["companies"] if key.startswith(c)]
    return catalogue()["companies"][max(found, key=len)]["figure"] if found else "other"


def _hidden(*names: str) -> bool:
    return any(word in _plain(name) for name in names for word in catalogue()["hidden"])


# --- AWS's errors ------------------------------------------------------------------------------

def why(exc: BaseException, bedrock: Any = None, base_id: str = "", checking: bool = False) -> str:
    """The code of an error of AWS. Never log its message: it can hold the question."""
    if not isinstance(exc, ClientError):
        return "busy" if isinstance(exc, (ConnectionError, HTTPClientError, OSError)) else "failed"
    name, text = exc.response.get("Error", {}).get("Code", ""), exc.response.get("Error", {}).get("Message", "") or ""
    http = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") or 0
    if name in _DENIED and re.search(r"not authorized to perform: ?(bedrock|sts):", text, re.IGNORECASE):
        return "needs-permissions"
    if "use case details" in text.lower():
        return "needs-form"
    if (name in _DENIED or name == "ValidationException") and re.search(r"data retention|aws_review", text, re.IGNORECASE):
        return "needs-review"
    if name in _BUSY or http == 429 or http >= 500:
        return "busy"
    if name in _DENIED:
        return _availability(bedrock, base_id) if bedrock is not None and base_id else "ask-aws"
    if name == "ResourceNotFoundException":
        return "gone"
    if checking and name == "ValidationException" and "tool" in text.lower():
        return "no-tools"
    if not checking and name == "ValidationException" and _TOO_LONG.search(text):
        return "used-up"
    return "failed"


def _availability(bedrock: Any, base_id: str) -> str:
    """Why AWS refuses a model that our own permissions allow."""
    try:
        have = bedrock.get_foundation_model_availability(modelId=base_id)
    except (BotoCoreError, ClientError) as exc:
        if isinstance(exc, ClientError) and exc.response.get("Error", {}).get("Code") in _DENIED:
            return "needs-permissions"
        return why(exc)
    agreement = have["agreementAvailability"]["status"]
    if have["regionAvailability"] == "NOT_AVAILABLE":
        return "not-here"
    if agreement == "PENDING":
        return "starting"
    return "needs-admin" if agreement in ("NOT_AVAILABLE", "ERROR") else "ask-aws"


def _name_of(exc: BaseException) -> str:
    return exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else type(exc).__name__


# --- the list ----------------------------------------------------------------------------------

def _ms(moment: Any) -> int:
    return int(moment.timestamp() * 1000) if isinstance(moment, datetime) else 0


def _and(words: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(words[:-1]), words[-1]])) if words else ""


def _areas(regions: Iterable[str]) -> list[str]:
    """The parts of the world these Regions are in."""
    regions = sorted(set(regions))
    found = []
    for region in regions:
        area = next((text for start, text in AREAS.items() if region.startswith(start)), region)
        if area == "the EU" and any(r.startswith("eu-") and r not in EU for r in regions):
            area = "Europe"
        if area not in found:
            found.append(area)
    return found


def _routes(model_id: str, on_demand: bool, profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every way to reach a model, the nearest first. The ARNs say where it runs, not the name of the profile."""
    here = [{"id": model_id, "where": "region", "whereText": "Stays in this Region"}] if on_demand else []
    inside, world = [], []
    for profile in profiles:
        arns = [m.get("modelArn", "") for m in profile.get("models", [])]
        if model_id not in [a.partition("foundation-model/")[2] for a in arns]:
            continue
        regions = [(a.split(":") + [""] * 4)[3] for a in arns]
        if all(regions) and not profile["inferenceProfileId"].startswith("global."):
            inside.append((not set(regions) <= EU, len(_areas(regions)), len(set(regions)), profile["inferenceProfileId"], regions))
        else:
            world.append(profile["inferenceProfileId"])
    return [
        *here,
        *({"id": profile_id, "where": "geo", "outside": outside, "whereText": f"Stays in {_and(_areas(regions))}"}
          for outside, _, _, profile_id, regions in sorted(inside)),
        *({"id": profile_id, "where": "world", "whereText": "May run anywhere in the world"} for profile_id in sorted(world))]


def build(foundation: list[dict[str, Any]], profiles: list[dict[str, Any]], region: str, allow_global: bool) -> dict[str, Any]:
    """The models that can be used from this Region, and why others cannot. region: of the lists.

    A model has one line, with its nearest route. Its other permitted routes are lines with other: true, only for
    agents that already use them: a saved choice goes on working when AWS adds a nearer route."""
    profiles = [p for p in profiles if p.get("type") == "SYSTEM_DEFINED" and p.get("status") == "ACTIVE"]
    lines: list[dict[str, Any]] = []
    left_out: list[dict[str, str]] = []
    known: list[str] = []            # names AWS offers here in some way
    meta: set[bool] = set()          # is it being retired, for each model of Meta
    for model in foundation:
        model_id, name = model["modelId"], model.get("modelName") or model["modelId"]
        company = model.get("providerName") or "Other"
        if "TEXT" not in model.get("inputModalities", []) or "TEXT" not in model.get("outputModalities", []) or _hidden(name, model_id):
            continue
        life = model.get("modelLifecycle") or {}
        legacy, is_meta = life.get("status") == "LEGACY", figure(company) == catalogue()["companies"]["meta"]["figure"]
        if is_meta:
            meta.add(legacy)
        routes = _routes(model_id, "ON_DEMAND" in model.get("inferenceTypesSupported", []), profiles)
        if not routes:
            continue
        known.append(name)
        for route in routes:
            other = route is not routes[0]
            outside = route.get("outside", route["where"] == "world" or region not in EU)
            refused = outside and not allow_global
            if not other and (refused or legacy):
                why = WHY_NOT["global"] if route["where"] == "world" else "Processing outside the EU is switched off."
                left_out.append({"company": company, "name": name, "why": WHY_NOT["legacy"] if legacy else why})
            if refused:
                continue
            lines.append({
                **({"outsideEU": True} if outside else {}), **({"other": True} if other else {}),
                "id": route["id"], "baseId": model_id, "name": name, "company": company, "where": route["where"],
                "whereText": route["whereText"], "legacy": legacy, "legacyAt": _ms(life.get("legacyTime")) if legacy else 0,
                "endsAt": _ms(life.get("endOfLifeTime")) if legacy else 0, "suggested": False})
    if meta == {True}:
        label = catalogue()["companies"]["meta"]["label"]
        left_out = [n for n in left_out if figure(n["company"]) != catalogue()["companies"]["meta"]["figure"]]
        left_out.append({"company": label, "name": "Llama", "why": WHY_NOT["meta"]})
    left_out += [{"company": m["company"], "name": m["name"], "why": WHY_NOT["region"]}
                 for m in catalogue()["models"] if m["name"] and not any(_fits(n, m["match"]) for n in known)]
    left_out += catalogue()["notHere"]
    _suggest(lines)
    usable = {(x["company"], x["name"]) for x in lines if not x["legacy"] and not x.get("other")}
    unique = {(n["company"], n["name"]): n for n in reversed(left_out) if (n["company"], n["name"]) not in usable}
    lines.sort(key=lambda x: (not x["suggested"], x["company"].lower(), x["name"].lower(), x["id"]))
    LOG.info("%d models can be used from %s", len(lines), region)
    return {"models": lines, "notHere": [dict(unique[k]) for k in sorted(unique, key=lambda k: (k[0].lower(), k[1].lower()))]}


def _suggest(lines: list[dict[str, Any]]) -> None:
    """One suggestion for a company: the first of the catalogue that can be used here."""
    done = set()
    for match in catalogue()["suggested"]:
        for line in lines:
            if not line["legacy"] and not line.get("other") and line["company"] not in done and _fits(line["name"], match):
                line["suggested"] = True
                done.add(line["company"])


def _pages(bedrock: Any) -> list[dict[str, Any]]:
    found, more = [], {}
    while True:
        page = bedrock.list_inference_profiles(typeEquals="SYSTEM_DEFINED", maxResults=100, **more)
        found += page.get("inferenceProfileSummaries", [])
        if not page.get("nextToken"):
            return found
        more = {"nextToken": page["nextToken"]}


def refresh(bedrock: Any, now_ms: int) -> dict[str, Any]:
    """Ask AWS for the list and store it. On an error the old list stays and people see why."""
    region = getattr(getattr(bedrock, "meta", None), "region_name", "") or os.environ.get("AWS_REGION", "")
    try:
        foundation = bedrock.list_foundation_models(byOutputModality="TEXT").get("modelSummaries", [])
        allow_global = os.environ.get("MODELS_ALLOW_GLOBAL") == "true"
        built = build(foundation, _pages(bedrock), region, allow_global)
    except (BotoCoreError, ClientError) as exc:
        code = why(exc)
        # Listing needs no agreement with the maker of a model: a refusal is always about our permissions.
        problem = {"ask-aws": "needs-permissions"}.get(code, code if code in ("needs-permissions", "busy") else "failed")
        LOG.warning("the models could not be listed: %s", _name_of(exc))
        db().transact([{"update": ("SETTING", "models"), "set": {"problem": problem, "refreshingAt": 0}}])
        return {"models": len(stored()["models"]), "problem": problem}
    db().transact([{"update": ("SETTING", "models"), "set": {
        **built, "refreshedAt": now_ms, "refreshingAt": 0, "problem": "", "allowGlobal": allow_global}}])
    return {"models": len(built["models"]), "problem": ""}


def stored() -> dict[str, Any]:
    """The list as it was last made. allowGlobal is the setting then, None when it was not stored yet."""
    have = db().get("SETTING", "models") or {}
    empty: dict[str, Any] = {"models": [], "notHere": [], "refreshedAt": 0, "refreshingAt": 0, "problem": "",
                             "allowGlobal": None}
    result = {k: have.get(k, v) for k, v in empty.items()}
    # A previous list can outlive a tighter setting. This also protects already assigned
    # models, the daily check and delayed events until a fresh list arrives.
    if os.environ.get("MODELS_ALLOW_GLOBAL") != "true":
        result["models"] = [m for m in result["models"] if not m.get("outsideEU") and m["where"] != "world"]
    return result


def find(model_id: str) -> dict[str, Any] | None:
    return next((m for m in stored()["models"] if m["id"] == model_id), None) if model_id else None


# --- the state of one model --------------------------------------------------------------------

def _checking(row: dict[str, Any], now_ms: int) -> bool:
    return bool(row.get("checkingAt")) and now_ms - row["checkingAt"] < CHECKING_MS


def _state(row: dict[str, Any] | None, now_ms: int) -> dict[str, Any]:
    row = row or {}
    status, code = row.get("status") or "unchecked", row.get("code") or ""
    if row.get("stoppedAt"):
        status, code = "stopped", row.get("stoppedCode") or "stopped"
    elif _checking(row, now_ms):
        status, code = "checking", ""
    elif status == "ready" and now_ms - row.get("checkedAt", 0) > GOOD_FOR_MS:
        status, code = "unchecked", ""
    return {"status": status, "code": code, "checkedAt": row.get("checkedAt", 0)}


def state(model_id: str, now_ms: int) -> dict[str, Any]:
    """{status, code, checkedAt}. The code of a stopped model says what stopped it."""
    return _state(db().get("MODEL", model_id) if model_id else None, now_ms)


def _price(known: dict[str, Any], tokens_per_day: int) -> tuple[str, int | None]:
    """The level of its price, and the most a day can cost in USD. Unknown stays unknown."""
    price, out = known["input"], known["output"]
    if not price or out is None or not known["priceSource"]:
        return "unknown", None
    level = "low" if price < 1 else "medium" if price < 4 else "high"
    return level, math.ceil(round(tokens_per_day / 1_000_000 * price * max(1, out / (5 * price)), 6))


def public(line: dict[str, Any], row: dict[str, Any] | None, now_ms: int, tokens_per_day: int) -> dict[str, Any]:
    """One model for the page. A stopped model that is being checked shows the check, so the page waits for it."""
    known, now = entry(line["name"]), _state(row, now_ms)
    if now["status"] == "stopped" and _checking(row or {}, now_ms):
        now = {**now, "status": "checking", "code": ""}
    text, step = text_of(now["code"])
    if now["status"] == "stopped" and now["code"] not in LASTING:
        step = TEXTS["stopped"][1]
    price, most = _price(known, tokens_per_day)
    return {
        "id": line["id"], "name": line["name"], "company": line["company"], "figure": figure(line["company"]),
        "outfit": known["outfit"], "about": known["sentence"] or f"A text model from {line['company']}.",
        "price": price, "mostPerDay": most, "where": line["where"], "whereText": line["whereText"],
        "status": now["status"], "code": now["code"], "statusText": text, "step": step, "checkedAt": now["checkedAt"],
        "investigates": bool(known["investigates"]["ok"]), "fixes": bool(known["fixes"]["ok"]),
        "suggested": bool(line.get("suggested", any(_fits(line["name"], m) for m in catalogue()["suggested"]))),
        "legacy": bool(line.get("legacy")), "legacyAt": line.get("legacyAt", 0), "endsAt": line.get("endsAt", 0),
        **({"other": True} if line.get("other") else {}),
    }


def claim_check(model_id: str, now_ms: int) -> bool:
    """True for the one caller who may start a check now."""
    return db().transact([{"update": ("MODEL", model_id), "set": {"checkingAt": now_ms},
                           "if": [("checkingAt", "<=?", now_ms - CHECKING_MS)]}])


def claim_refresh(now_ms: int) -> bool:
    return db().transact([{"update": ("SETTING", "models"), "set": {"refreshingAt": now_ms},
                           "if": [("refreshingAt", "<=?", now_ms - REFRESHING_MS)]}])


# --- the check ---------------------------------------------------------------------------------

def _ping(line: dict[str, Any], bedrock: Any, runtime: Any) -> str:
    """'' when the model called the harmless tool, else a code."""
    from . import model_limits  # here, so that the crew room and the fixer do not load it

    project = os.environ.get("MODEL_REVIEW_PROJECT_ID", "")
    request: dict[str, Any] = {
        "modelId": line["id"], "messages": [{"role": "user", "content": [{"text": PING_TEXT}]}],
        "toolConfig": {"tools": [{"toolSpec": PING}], "toolChoice": {"auto": {}}},
        "inferenceConfig": {"maxTokens": most_out(entry(line["name"]), PING_TOKENS)},
        **({"projectIdentifier": project} if project and entry(line["name"])["review"] else {}),
    }
    began, code = time.monotonic(), "failed"
    for turn in range(PING_TRIES):
        if turn:
            if time.monotonic() - began > PING_SECONDS / 2:
                break
            _sleep(2 if code == "busy" else 0)
        booked = model_limits.estimate(request)
        day = model_limits.book("check", booked)
        try:
            answer = runtime.converse(**request)
        except (BotoCoreError, ClientError) as exc:
            LOG.warning("the check of %s failed: %s", line["id"], _name_of(exc))
            if isinstance(exc, ClientError) and _name_of(exc) not in {"ModelTimeoutException", "ModelErrorException", "InternalServerException"}:
                model_limits.settle("check", day, booked, 0)
            code = why(exc, bedrock, line["baseId"], checking=True)
            if code != "busy":
                return code
            continue
        usage = answer.get("usage") or {}
        real = model_limits.counted(usage) if {"inputTokens", "outputTokens"} <= usage.keys() else booked
        model_limits.settle("check", day, booked, real)
        model_limits.metric(CountedTokens=real)
        content = ((answer.get("output") or {}).get("message") or {}).get("content") or []
        if any((block.get("toolUse") or {}).get("name") == PING["name"] for block in content):
            return ""
        # Cut off, filtered or badly written says nothing about tools: it can go well the next time.
        code = "no-tools" if answer.get("stopReason") in ("end_turn", "stop_sequence") else "no-answer"
    return code


def check(model_id: str, bedrock: Any, runtime: Any, now_ms: int) -> dict[str, str]:
    """Ask the model to call a harmless tool, and store what came of it. A good check ends 'stopped'."""
    return _check(model_id, bedrock, runtime, now_ms)


def _check(model_id: str, bedrock: Any, runtime: Any, now_ms: int, keep_good: bool = False) -> dict[str, str]:
    """keep_good: a fault that will pass does not replace a good check that still counts."""
    line = find(model_id)
    if line:
        code = _ping(line, bedrock, runtime)
    else:
        code = "gone" if stored()["refreshedAt"] else "failed"
    status = "ready" if not code else code if code in LASTING else "busy"
    row = db().get("MODEL", model_id) or {}
    new: dict[str, Any] = {"status": status, "code": code, "checkedAt": now_ms, "checkingAt": 0}
    if not code:
        new.update(stoppedAt=0, stoppedCode="", failedInARow=0)
    elif row.get("stoppedAt") and code in LASTING:
        new["stoppedCode"] = code
    elif keep_good and status == "busy" and _state({**row, "checkingAt": 0}, now_ms)["status"] == "ready":
        new = {"checkingAt": 0}
    db().transact([{"update": ("MODEL", model_id), "set": new}])
    return {"status": status, "code": code}


# --- failures, stopping and messages -----------------------------------------------------------

def succeeded(model_id: str) -> None:
    """The model gave a good answer."""
    if (db().get("MODEL", model_id) or {}).get("failedInARow"):
        db().transact([{"update": ("MODEL", model_id), "set": {"failedInARow": 0}}])


def failed(model_id: str, code: str, now_ms: int) -> bool:
    """A chat or a draft ended with this code. True when that stopped the model; then people are told."""
    if code not in LASTING | IN_A_ROW:
        return False
    for _ in range(cases.TRIES):
        row = db().get("MODEL", model_id) or {}
        if row.get("stoppedAt"):
            return False
        before = row.get("failedInARow", 0)
        stops = code in LASTING or before + 1 >= FAILURES_IN_A_ROW
        if db().transact([{
            "update": ("MODEL", model_id),
            "set": {"failedInARow": before + 1, **({"stoppedAt": now_ms, "stoppedCode": code} if stops else {})},
            "if": [("failedInARow", "=?", before), ("stoppedAt", "=?", 0)],
        }]):
            break
    else:
        raise cases.Busy("the state of a model could not be changed")
    if stops:
        LOG.warning("%s is stopped: %s", model_id, code)
        try:
            _tell_stopped(model_id, _users().get(model_id, []), now_ms)
        except (BotoCoreError, ClientError) as exc:
            LOG.warning("the message was not stored, the daily check tries again: %s", _name_of(exc))
    return stops


def _users() -> dict[str, list[dict[str, Any]]]:
    """The agents that use a named model, by model."""
    found: dict[str, list[dict[str, Any]]] = {}
    for agent in sorted(db().query("AGENT"), key=lambda a: a.get("createdAt", 0)):
        if agent.get("model"):
            found.setdefault(agent["model"], []).append(agent)
    return found


def _tell(model_id: str, name: str, note: dict[str, Any], once: Op, now_ms: int) -> bool:
    return cases.tell(f"{name}-{hashlib.sha256(model_id.encode()).hexdigest()[:12]}{once.pop('ending', '')}", note,
                      also=[once], now=now_ms / 1000)


def _called(model_id: str, agents: list[dict[str, Any]]) -> str:
    return (find(model_id) or {}).get("name") or agents[0].get("modelName") or model_id


def _tell_stopped(model_id: str, agents: list[dict[str, Any]], now_ms: int) -> bool:
    row = db().get("MODEL", model_id) or {}
    at = row.get("stoppedAt", 0)
    if not agents or not at or row.get("toldStopped") == at:
        return False
    note = notify.note(
        "model-stopped", notify.UPDATE, f"{_called(model_id, agents)} is stopped. {text_of(row.get('stoppedCode') or 'stopped')[0]}",
        todo=[f"Choose another model for {_and([a['name'] for a in agents])}, or press Check again."],
        waiting="Until then AWS's agent writes the fixes. It investigates as before.")
    return _tell(model_id, "model-stopped", note, {
        "ending": f"-{at}", "update": ("MODEL", model_id), "set": {"toldStopped": at},
        "if": [("stoppedAt", "=", at), ("toldStopped", "<?", at)]}, now_ms)


def _tell_legacy(line: dict[str, Any], agents: list[dict[str, Any]], now_ms: int) -> bool:
    if not agents or (db().get("MODEL", line["id"]) or {}).get("toldLegacy"):
        return False
    who = f"Choose another model for {_and([a['name'] for a in agents])}."
    ends = datetime.fromtimestamp(line["endsAt"] / 1000, timezone.utc) if line["endsAt"] else None
    headline = f"{line['name']} stops on {ends.day} {ends:%B}. {who}" if ends else f"AWS is retiring {line['name']}. {who}"
    return _tell(line["id"], "model-legacy", notify.note("model-legacy", notify.UPDATE, headline), {
        "update": ("MODEL", line["id"]), "set": {"toldLegacy": 1}, "if": [("toldLegacy", "=?", 0)]}, now_ms)


def daily(bedrock: Any, runtime: Any, now_ms: int) -> dict[str, int]:
    """Once a day: the list, every model that is used or stopped, and the messages nobody got yet."""
    refresh(bedrock, now_ms)
    users, lines = _users(), {m["id"]: m for m in stored()["models"]}
    stopped = [r["sk"] for r in db().query("MODEL") if r.get("stoppedAt")]
    checked = told = 0
    for model_id in sorted({*users, *stopped}):
        try:
            _check(model_id, bedrock, runtime, now_ms, keep_good=True)
            checked += 1
            told += _tell_stopped(model_id, users.get(model_id, []), now_ms)
            if lines.get(model_id, {}).get("legacy"):
                told += _tell_legacy(lines[model_id], users.get(model_id, []), now_ms)
        except (BotoCoreError, ClientError) as exc:  # the others still get their turn
            LOG.error("the daily check of %s failed: %s", model_id, _name_of(exc))
    return {"models": len(lines), "checked": checked, "told": told}
