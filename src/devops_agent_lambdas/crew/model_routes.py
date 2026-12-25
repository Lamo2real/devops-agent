"""The model an agent uses: the list to choose from, the choice on the agent, and what the page says about it.

app.route() asks route() after desk_routes; every call here is behind the sign-in.

    GET  /api/models                every model that can be chosen here, its state, and what is not here
    POST /api/models/refresh        asks AWS for the list again, in the background: {refreshing: true}
    POST /api/models/check {id}     one small real call to the model, in the background; read the list until
                                    the model is not "checking" any more

The model Lambda does everything that needs Amazon Bedrock. This one only reads what it stored, and asks it.
All of it is off without MODEL_FUNCTION_NAME: then no answer has a field about models but GET /api/board.
"""

from __future__ import annotations

import importlib
import logging
import os
import time
from typing import Any

from .. import cases
from ..table import db
from . import app

LOG = logging.getLogger(__name__)

AWS = "AWS chooses"
REFRESHING_MS = 120 * 1000  # after this long a refresh that never ended is not running any more
AWS_CHOOSES = {"id": "", "name": AWS, "company": "", "figure": "", "outfit": 0, "status": "ready", "statusText": "",
               "investigates": True, "fixes": True, "legacy": False, "legacyAt": 0, "endsAt": 0}
UNKNOWN = "This model is not in the list."
REFUSED = {
    "unknown": (400, UNKNOWN),
    "unchecked": (409, "Check this model first."),
    "not-ready": (409, "This model cannot be used now. Press Check again."),
    "legacy": (409, "AWS is retiring this model. Choose another one."),
    "price-unknown": (409, "We do not know the price."),
}


def enabled() -> bool:
    return bool(os.environ.get("MODEL_FUNCTION_NAME"))


def _models() -> Any:
    """models.py, loaded when first used: with the switch off nothing needs it."""
    return importlib.import_module("devops_agent_lambdas.models")


def _limits() -> Any:
    return importlib.import_module("devops_agent_lambdas.model_limits")


def _refuse(code: str) -> Exception:
    if code == "off":
        return app.HttpError(409, " ".join(_models().text_of("off")), "off")
    return app.HttpError(*REFUSED[code], code)


def _allow_global() -> bool:
    return os.environ.get("MODELS_ALLOW_GLOBAL") == "true"


def _offered(line: dict[str, Any] | None) -> bool:
    """The stored list can be a day older than MODELS_ALLOW_GLOBAL."""
    return bool(line) and (line["where"] != "world" or _allow_global())


def _public(line: dict[str, Any], row: dict[str, Any] | None, deps: dict[str, Any]) -> dict[str, Any]:
    return _models().public(line, row, deps["now_ms"](), _limits().per_day())


# --- the list --------------------------------------------------------------------------------

def _reads_code() -> bool:
    """Code fixes are on and GitHub takes their key: without it a model cannot read the project."""
    if os.environ.get("CODE_FIXES") != "true":
        return False
    try:
        return bool(app.github_reader().private_visible)
    except app.HttpError:  # nobody has said yet which GitHub account this is
        return False


def _list(deps: dict[str, Any]) -> dict[str, Any]:
    if not enabled():
        return {"enabled": False, "allowGlobal": False, "readsCode": False, "refreshedAt": 0, "refreshing": False, "problem": "",
                "problemText": "", "tokens": {"used": 0, "most": 0}, "companies": [], "models": [], "notHere": []}
    store, now, stored = deps["store"], deps["now_ms"](), _models().stored()
    rows = {row["sk"]: row for row in store.list("MODEL")}
    used = {agent.get("model") for agent in store.list("AGENT")}
    # One that AWS is retiring, or a route that is not the nearest any more, is shown only to those who still use it.
    shown = [_public(line, rows.get(line["id"]), deps) for line in stored["models"]
             if _offered(line) and (not (line.get("legacy") or line.get("other")) or line["id"] in used)]
    shown.sort(key=lambda m: (not m["suggested"], m["company"].lower(), m["name"].lower()))
    names = sorted({m["company"] for m in shown}, key=str.lower)
    problem = stored.get("problem") or ""
    # Made with another MODELS_ALLOW_GLOBAL: it counts as old, so the page asks for a new one by itself.
    outdated = stored.get("allowGlobal") not in (None, _allow_global())
    day = time.strftime("%Y-%m-%d", time.gmtime(now / 1000))
    return {
        "enabled": True, "allowGlobal": _allow_global(), "readsCode": _reads_code(),
        "refreshedAt": 0 if outdated else stored.get("refreshedAt") or 0, "refreshing": (stored.get("refreshingAt") or 0) > now - REFRESHING_MS,
        "problem": problem, "problemText": _models().text_of(problem)[0],
        "tokens": {"used": (db().get("COUNT", f"{day}#model-tokens") or {}).get("used") or 0, "most": _limits().per_day()},
        "companies": [{"name": name, "count": sum(m["company"] == name for m in shown)} for name in names],
        "models": shown, "notHere": stored.get("notHere") or []}


def _ask(deps: dict[str, Any], payload: dict[str, Any], key: tuple[str, str], flag: str) -> None:
    """Hand the work to the model Lambda. When it cannot be reached the next press may try at once."""
    try:
        deps["invoke_model"](payload)
    except Exception:
        deps["store"].upsert(*key, {flag: 0})
        raise


def route(method: str, path: str, event: dict[str, Any], user: str, deps: dict[str, Any]) -> dict[str, Any] | None:
    """The answer, or None when this path is not one of these."""
    wanted = {"/api/models": "GET", "/api/models/refresh": "POST", "/api/models/check": "POST"}.get(path)
    if not wanted:
        return None
    if method != wanted:
        raise app.HttpError(405, "method not allowed")
    if method == "GET":
        return app.respond(200, _list(deps))
    if not enabled():
        raise _refuse("off")
    if path == "/api/models/refresh":
        if _models().claim_refresh(deps["now_ms"]()):
            _ask(deps, {"refresh": True}, ("SETTING", "models"), "refreshingAt")
        return app.respond(202, {"refreshing": True})
    model = app._body(event).get("id")
    if not isinstance(model, str) or not _offered(_models().find(model)):
        raise _refuse("unknown")
    if _models().claim_check(model, deps["now_ms"]()):
        _ask(deps, {"check": model}, ("MODEL", model), "checkingAt")
    return app.respond(202, {"id": model, "status": "checking"})


# --- the choice on an agent ------------------------------------------------------------------

def chosen(data: dict[str, Any], agent: dict[str, Any], user: str, deps: dict[str, Any]) -> dict[str, Any]:
    """The fields to store on the agent, or {} when the save does not change its model."""
    if "model" not in data:
        return {}
    model = data["model"]
    if not isinstance(model, str):
        raise _refuse("unknown")
    if model == (agent.get("model") or ""):
        return {}  # also one that is stopped or retired: other changes must still be possible
    fields = {"model": model, "modelName": "", "modelSetBy": user, "modelSetAt": deps["now_ms"]()}
    if not model:
        return fields
    if not enabled():
        raise _refuse("off")
    line = _models().find(model)
    if not _offered(line) or line.get("other"):
        raise _refuse("unknown")
    if line.get("legacy"):
        raise _refuse("legacy")
    status = _models().state(model, deps["now_ms"]())["status"]
    if status != "ready":
        raise _refuse("unchecked" if status in ("unchecked", "checking") else "not-ready")
    if _public(line, deps["store"].get("MODEL", model), deps)["price"] == "unknown" and data.get("priceUnknownOk") is not True:
        raise _refuse("price-unknown")
    return {**fields, "modelName": line["name"]}


def only_model(data: dict[str, Any], agent: dict[str, Any]) -> bool:
    """This save changes the model of an agent at work and nothing else, so AWS needs no deploy.
    Newer text of a playbook is a change too: Save changes is what uploads it."""
    if agent.get("status") != "ready" or "model" not in data or data["model"] == (agent.get("model") or ""):
        return False
    applied = agent.get("applied") or {}
    if applied.get("ordersHash") and applied["ordersHash"] != app.orders_digest(agent.get("orders", "")):
        return False
    now = {"tools": agent.get("tools", []), "accounts": agent.get("accounts", []),
           "name": agent["name"], "skills": agent.get("skills", []), "repos": agent.get("repos", []),
           "orders": agent.get("orders", ""), "codeReview": bool(agent.get("codeReview", True))}
    if any(key in data and data[key] != value for key, value in now.items()):
        return False
    return not app.stale_skills((agent.get("applied") or {}).get("skills") or {}, app.skills())


def note_choice(before: dict[str, Any], fields: dict[str, Any], user: str) -> None:
    """The line of History for a new choice."""
    if fields:
        old = (before.get("modelName") or before["model"]) if before.get("model") else AWS
        db().transact([cases.log_op(user, f"the model of {before['name']}", old, fields["modelName"] or AWS)])


def takes_chat(agent: dict[str, Any]) -> bool:
    return enabled() and bool(agent.get("model"))


# --- what the page says ----------------------------------------------------------------------

def _model_of(agent: dict[str, Any], deps: dict[str, Any]) -> dict[str, Any]:
    model = agent.get("model") or ""
    if not model:
        return dict(AWS_CHOOSES)
    line = _models().find(model)
    if not _offered(line):  # removed or no longer permitted
        return {**AWS_CHOOSES, "id": model, "name": agent.get("modelName") or model, "figure": "other", "status": "gone",
                "statusText": _models().text_of("gone")[0], "investigates": False, "fixes": False}
    found = _public(line, deps["store"].get("MODEL", model), deps)
    return {key: found[key] for key in AWS_CHOOSES}


def agent_fields(agent: dict[str, Any], deps: dict[str, Any]) -> dict[str, Any]:
    """What public_agent adds: the model, and one sentence about who does what. {} with the switch off."""
    if not enabled():
        return {}
    model, fixes = _model_of(agent, deps), os.environ.get("CODE_FIXES") == "true"
    if not model["id"]:
        does = "AWS's agent chats, investigates and writes fixes." if fixes else "AWS's agent chats and investigates."
    elif model["status"] == "stopped" or model["status"] in _models().LASTING:
        does = f"{model['name']} is stopped. AWS's agent investigates{' and writes fixes' if fixes else ''}."
    elif fixes:
        does = f"{model['name']} chats and writes fixes. A person merges them. AWS's agent investigates."
    else:
        does = f"{model['name']} chats. AWS's agent investigates."
    return {"model": model, "does": does}


def setup_step(deps: dict[str, Any]) -> dict[str, str] | None:
    """The line about models on Setup, or None with the switch off."""
    if not enabled():
        return None
    missing = _models().stored().get("problem") == "needs-permissions"
    return {"id": "models", "title": "Models", "state": "warn" if missing else "ok",
            "help": _models().text_of("needs-permissions")[0] if missing else "On. Choose a model on the page of each agent."}
