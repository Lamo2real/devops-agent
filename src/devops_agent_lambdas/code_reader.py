"""Reading the code of an agent's project: list its files, and read one file at a commit.

The model Lambda calls this one, because a model must never run where the GitHub key is.
The caller names an agent, never a repository: the repository is looked up here. Nothing
but these two things can be asked, and only reading is possible: with a GitHub App the
token has contents: read, and with a stored token nothing but GET is sent.

  {"list": {"agent_id", "commit", "under"}}  -> {"ok", "commit", "paths", "cut"}
  {"read": {"agent_id", "commit", "path"}}   -> {"ok", "commit", "path", "text", "cut"}
  anything that cannot be answered           -> {"ok": False, "code": one of the codes below}

Without a commit it is the newest one of the default branch. Files that can hold secrets
are refused, links are never followed, and what looks like a secret is taken out of the text.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from http.client import HTTPException
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from . import github_app, notify
from .table import Table

LOG = logging.getLogger(__name__)
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

PATHS_MOST = 1000
TEXT_MOST = 200_000  # characters in an answer
BYTES_MOST = 1_000_000  # a bigger file is not fetched at all
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
REFUSED = [re.compile(p, re.IGNORECASE) for p in (
    r"(^|/)\.env($|[./-])",
    r"\.env(rc)?$",  # also prod.env and .envrc
    r"\.tfstate($|\.)",
    r"(^|/)\.terraform/",
    r"\.(pem|key|p12|pfx|jks|keystore|ppk)$",
    r"(^|/)id_(rsa|dsa|ecdsa|ed25519)",
    r"(^|/)\.git/",
    r"(^|/)(\.netrc|\.npmrc|\.pypirc)$",
    r"(^|/)\.aws/",
)]

_CLIENTS: dict[str, Any] = {}


class Refused(Exception):
    """No answer; code says why."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def client(name: str) -> Any:
    if name not in _CLIENTS:
        _CLIENTS[name] = Table() if name == "table" else boto3.client(name, config=Config(
            retries={"mode": "standard", "max_attempts": 3}, connect_timeout=5, read_timeout=10))
    return _CLIENTS[name]


def allowed(path: str) -> bool:
    """May this path be shown? Not when it can hold secrets or points outside the repository."""
    if path.startswith("/") or ".." in path or "\\" in path:
        return False
    return not any(p.search(path) for p in REFUSED)


def secret() -> dict[str, Any]:
    try:
        raw = client("secretsmanager").get_secret_value(SecretId=os.environ["GITHUB_SECRET_ARN"]).get("SecretString") or ""
        value = json.loads(raw)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("ResourceNotFoundException", "InvalidRequestException"):
            raise
        raise Refused("no-key") from None  # made by Terraform, no value yet
    except ValueError:
        raise Refused("no-key") from None
    if not isinstance(value, dict) or not (value.get("token") or (value.get("app_id") and value.get("private_key"))):
        raise Refused("no-key")
    return value


def connect(agent_id: str) -> github_app.Repo:
    agent = client("table").get("AGENT", agent_id) if agent_id else None
    projects = list(((agent or {}).get("applied") or {}).get("repos") or {})
    if len(projects) != 1:
        raise Refused("no-project")
    return github_app.Repo.connect(f"{os.environ['GITHUB_OWNER']}/{projects[0]}", secret(), read_only=True)


def commit_of(repo: github_app.Repo, commit: str) -> str:
    if not commit:
        return repo.default_branch()[1]
    if not COMMIT.fullmatch(commit):  # it goes into an address; a branch name is not a commit
        raise Refused("not-found")
    return commit


def list_files(given: dict[str, Any]) -> dict[str, Any]:
    under = _text(given, "under").strip()
    under = "" if under == "." else under.removeprefix("./")
    if not allowed(under) or not allowed(under.rstrip("/") + "/" if under else ""):
        raise Refused("not-allowed")
    under = under.rstrip("/")
    repo = connect(_text(given, "agent_id"))
    commit = commit_of(repo, _text(given, "commit"))
    every, cut = repo.paths(commit)
    paths = [p for p in every if (not under or p == under or p.startswith(under + "/")) and allowed(p)]
    return {"ok": True, "commit": commit, "paths": [notify.redact(p) for p in paths[:PATHS_MOST]],
            "cut": cut or len(paths) > PATHS_MOST}


def read_file(given: dict[str, Any]) -> dict[str, Any]:
    path = _text(given, "path").strip().removeprefix("./")
    if not path:
        raise Refused("not-found")
    if not allowed(path):
        raise Refused("not-allowed")
    repo = connect(_text(given, "agent_id"))
    commit = commit_of(repo, _text(given, "commit"))
    entry = find(repo, commit, path)
    if int(entry.get("size") or 0) > BYTES_MOST:
        raise Refused("too-large")
    try:
        text = base64.b64decode(repo.api("GET", f"/git/blobs/{entry['sha']}")["content"]).decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("not-text") from None
    if "\0" in text:
        raise Refused("not-text")
    text = notify.redact(text)  # all of it first: a cut in a key would hide what it is
    return {"ok": True, "commit": commit, "path": notify.redact(path), "text": text[:TEXT_MOST], "cut": len(text) > TEXT_MOST}


def find(repo: github_app.Repo, commit: str, path: str) -> dict[str, Any]:
    """The file in git's own tree, folder by folder. GitHub's address for contents would follow a link."""
    tree, parts = commit, path.split("/")
    for n, part in enumerate(parts, 1):
        entries = repo.api("GET", f"/git/trees/{tree}").get("tree", [])
        entry = next((e for e in entries if e.get("path") == part), None)
        if entry is None:
            raise Refused("not-found")
        if entry.get("mode") == github_app.SYMLINK:
            raise Refused("link")
        if n == len(parts) and entry.get("mode") in github_app.FILE_MODES:
            return entry
        if entry.get("type") != "tree":  # a file in the middle of the path, or a submodule
            break
        tree = entry["sha"]
    raise Refused("not-found")


def code_of(exc: github_app.GitHubError) -> str:
    if exc.status == 429 or exc.status >= 500:
        return "busy"
    if exc.status in (409, 422):  # an empty repository, or no such commit
        return "not-found"
    if exc.status:
        return "refused"
    # No answer at all is a network error; without one, the key in the secret cannot be used.
    return "busy" if isinstance(exc.__context__, (OSError, HTTPException)) else "no-key"


def _text(given: dict[str, Any], name: str) -> str:
    value = given.get(name)
    return value if isinstance(value, str) else ""


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    for name, step in (("list", list_files), ("read", read_file)):
        if isinstance(event.get(name), dict):
            try:
                return step(event[name])
            except Refused as exc:
                return {"ok": False, "code": exc.code}
            except github_app.GitHubError as exc:
                code = code_of(exc)
                LOG.warning("could not %s: %s (GitHub %s)", name, code, exc.status)  # its message can hold a path
                return {"ok": False, "code": code}
    raise ValueError("neither list nor read")
