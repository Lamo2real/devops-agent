"""Read repository facts from the public GitHub REST API.

The AWS DevOps Agent reaches GitHub through its own GitHub App registration;
the crew app only needs names and numeric ids, which GitHub shows publicly for
public repositories. Private repositories are imported with their id.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

API = "https://api.github.com"
NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
PAGE_SIZE = 100
MAX_PAGES = 10

HttpGet = Callable[[str], Any]


class GitHubError(Exception):
    pass


def http_get(url: str) -> Any:
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "devops-agent-crew-room",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        with urllib.request.urlopen(request, timeout=8) as response:  # noqa: S310 (fixed https host)
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise GitHubError("not found on GitHub (private repositories need their id)") from exc
        if exc.code == 403:
            raise GitHubError("GitHub rate limit reached, try again in a few minutes") from exc
        raise GitHubError(f"GitHub answered {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise GitHubError("GitHub could not be reached") from exc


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


def list_repos(owner: str, owner_type: str, get: HttpGet = http_get) -> list[dict[str, Any]]:
    """Public, unarchived repositories, most recently updated first (up to
    PAGE_SIZE * MAX_PAGES; the rest can still be imported by name)."""
    kind = "orgs" if owner_type == "organization" else "users"
    base = f"{API}/{kind}/{urllib.parse.quote(owner)}/repos?per_page={PAGE_SIZE}&sort=updated&type=public"
    found: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        batch = get(f"{base}&page={page}")
        found.extend(_repo(r) for r in batch if not r.get("archived"))
        if len(batch) < PAGE_SIZE:
            break
    return found


def get_repo(owner: str, name: str, get: HttpGet = http_get) -> dict[str, Any]:
    if not NAME.match(name):
        raise GitHubError("repository names use letters, digits, ., - and _")
    raw = get(f"{API}/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}")
    if raw.get("owner", {}).get("login", "").lower() != owner.lower():
        raise GitHubError(f"{name} belongs to another owner")
    return _repo(raw)
