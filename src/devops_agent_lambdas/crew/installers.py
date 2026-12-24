"""The installers of the desktop app, from the newest release of the product repository.

"Get the app" in the crew room offers these downloads. GitHub is read without a credential, and
its answer is kept a while. Whatever goes wrong here only means that the page offers installing
from the browser instead, so nothing in this module raises.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable

from . import github

LOG = logging.getLogger(__name__)

NAMES = ("Crew-Room.dmg", "Crew-Room-Setup.exe", "Crew-Room.AppImage", "Crew-Room.deb")
REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")
# The API gives this address; the page puts it behind a button, so nothing else gets through.
DOWNLOAD = re.compile(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/releases/download/[A-Za-z0-9_.-]+/([A-Za-z0-9_.-]+)")
TIMEOUT = 3    # seconds: the person is looking at the open dialog
TTL = 3600     # GitHub allows few calls without a credential, and AWS addresses are shared
RETRY = 300    # after a failure, or a release that has no installers (yet)

NONE: dict[str, Any] = {"version": "", "files": []}
_CACHE: dict[str, Any] = {}


def read_latest(repository: str) -> Any:
    return github.http("GET", f"{github.API}/repos/{repository}/releases/latest", timeout=TIMEOUT)


def pick(release: Any) -> dict[str, Any]:
    """The version and the installers in a release as GitHub describes it."""
    files = []
    for asset in release["assets"]:
        name, url, size = asset.get("name"), str(asset.get("browser_download_url")), asset.get("size")
        link = DOWNLOAD.fullmatch(url)
        if name in NAMES and asset.get("state") == "uploaded" and link and link[1] == name and isinstance(size, int) and size > 0:
            files.append({"name": name, "url": url, "size": size})
    return {"version": str(release["tag_name"]).removeprefix("v"), "files": files} if files else NONE


def latest(repository: str, read: Callable[[str], Any], now: float) -> dict[str, Any]:
    """{"version", "files": [{"name", "url", "size"}]}, with no files when there is nothing to offer."""
    if not REPOSITORY.fullmatch(repository):
        return NONE
    if _CACHE.get("repository") == repository and _CACHE["until"] > now:
        return _CACHE["value"]
    kept = _CACHE["value"] if _CACHE.get("repository") == repository else NONE
    try:
        value = pick(read(repository))
        ttl = TTL if value["files"] else RETRY
    except github.GitHubError as exc:
        LOG.warning("no newest release of the app: %s", exc)
        # 404: there is no release (any more), so an old link would be dead. Otherwise the last good
        # answer still holds: releases stay where they are.
        value, ttl = NONE if exc.status == 404 else kept, RETRY
    except Exception:  # GitHub's trouble, or an answer of another shape: never the page's problem
        LOG.warning("no answer about the newest release of the app", exc_info=True)
        value, ttl = kept, RETRY
    _CACHE.update(repository=repository, value=value, until=now + ttl)
    return value
