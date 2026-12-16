"""Read repository facts from GitHub: names, numeric ids, descriptions.

The AWS DevOps Agent reaches GitHub through its own GitHub App registration; the
crew app only needs to find repositories. With code fixes on, it reads with the
credential the fixer uses (the GitHub App key or a fine-grained token, in Secrets
Manager), so private repositories are listed and found by name too. The App is
asked for a token that can read metadata and nothing else. Without a credential it
reads the public API, and a private repository is imported with its id.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from .. import github_app

API = "https://api.github.com"
NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
PAGE_SIZE = 100
MAX_PAGES = 10

Call = Callable[..., Any]  # (method, url, token="", body=None) -> the JSON GitHub answered


class GitHubError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def http(method: str, url: str, token: str = "", body: Any = None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "devops-agent-crew-room",
        "X-GitHub-Api-Version": "2022-11-28",
        **({"Authorization": f"Bearer {token}"} if token else {}),
        **({"Content-Type": "application/json"} if data else {}),
    })
    try:
        with urllib.request.urlopen(request, timeout=8) as response:  # noqa: S310 (fixed https host)
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise GitHubError("not found on GitHub", 404) from exc
        if exc.code == 429 or exc.headers.get("X-RateLimit-Remaining") == "0" or exc.headers.get("Retry-After"):
            raise GitHubError("GitHub rate limit reached, try again in a few minutes", exc.code) from exc
        raise GitHubError(f"GitHub answered {exc.code}", exc.code) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise GitHubError("GitHub could not be reached") from exc


# --- the credential -------------------------------------------------------------------------

def credential(raw: str) -> dict[str, str] | None:
    """The token or GitHub App key in the code-fix secret (the fixer's format, the token
    first as there), or None while it holds neither."""
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    if value.get("token"):
        return {"token": str(value["token"])}
    if value.get("app_id") and value.get("private_key"):
        app = {"app_id": str(value["app_id"]), "private_key": str(value["private_key"])}
        return {**app, "installation_id": str(value["installation_id"])} if value.get("installation_id") else app
    return None


def _owner_path(owner: str, owner_type: str) -> str:
    return f"{'orgs' if owner_type == 'organization' else 'users'}/{urllib.parse.quote(owner)}"


def sign_in(secret: dict[str, str], owner: str, owner_type: str, call: Call = http) -> "Reader":
    """A reader with the token as it is, or with an App installation token that can only
    read metadata (never contents or pull requests: those are the fixer's)."""
    if "token" in secret:
        return Reader(owner, owner_type, call, secret["token"], "token")
    try:
        jwt = github_app.app_jwt(secret["app_id"], secret["private_key"])
    except github_app.GitHubError as exc:
        raise GitHubError(str(exc)) from exc
    installation = secret.get("installation_id") or call("GET", f"{API}/{_owner_path(owner, owner_type)}/installation", jwt)["id"]
    token = call("POST", f"{API}/app/installations/{urllib.parse.quote(str(installation))}/access_tokens", jwt,
                 {"permissions": {"metadata": "read"}})["token"]
    return Reader(owner, owner_type, call, token, "app")


# --- reading ------------------------------------------------------------------------------------

def _repo(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": raw["name"],
        "id": str(raw["id"]),
        "description": (raw.get("description") or "")[:200],
        "private": bool(raw.get("private")),
        "language": raw.get("language") or "",
        "url": raw.get("html_url") or "",
        "defaultBranch": raw.get("default_branch") or "main",
    }


def _owned_by(raw: dict[str, Any], owner: str) -> bool:
    return raw.get("owner", {}).get("login", "").lower() == owner.lower()


@dataclass(frozen=True)
class Reader:
    """GitHub as the crew room reads one owner's repositories."""

    owner: str
    owner_type: str
    call: Call = http
    token: str = ""
    kind: str = "public"  # "public" (no credential), "token" or "app"

    @property
    def private_visible(self) -> bool:
        return self.kind != "public"

    def _listing(self) -> str:
        if self.kind == "app":
            return f"{API}/installation/repositories?per_page={PAGE_SIZE}"
        if self.kind == "token":
            return f"{API}/user/repos?per_page={PAGE_SIZE}&sort=updated&affiliation=owner,organization_member"
        return f"{API}/{_owner_path(self.owner, self.owner_type)}/repos?per_page={PAGE_SIZE}&sort=updated&type=public"

    def list_repos(self) -> list[dict[str, Any]]:
        """Unarchived repositories, most recently updated first (up to PAGE_SIZE * MAX_PAGES;
        the rest can still be imported by name)."""
        base = self._listing()
        found: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            answer = self.call("GET", f"{base}&page={page}", self.token)
            batch = answer["repositories"] if self.kind == "app" else answer
            # A token also sees repositories of other owners it works on.
            found.extend(r for r in batch if not r.get("archived") and (self.kind != "token" or _owned_by(r, self.owner)))
            if len(batch) < PAGE_SIZE:
                break
        found.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
        return [_repo(r) for r in found]

    def get_repo(self, name: str) -> dict[str, Any]:
        if not NAME.match(name):
            raise GitHubError("repository names use letters, digits, ., - and _")
        raw = self.call("GET", f"{API}/repos/{urllib.parse.quote(self.owner)}/{urllib.parse.quote(name)}", self.token)
        if not _owned_by(raw, self.owner):
            raise GitHubError(f"{name} belongs to another owner")
        return _repo(raw)
