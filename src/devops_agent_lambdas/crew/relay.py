"""Pass failed GitHub Actions runs to the agent on their repository.

GitHub signs each webhook delivery with the secret the crew app made
(X-Hub-Signature-256). A failed run becomes an incident for the agent's AWS
DevOps Agent webhook (its event channel), signed with that webhook's own secret.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import urllib.error
import urllib.request
from typing import Any, Callable

FAILED = {"failure", "timed_out", "startup_failure"}
TIMEOUT_SECONDS = 8  # GitHub gives up on a delivery after 10 s

HttpPost = Callable[[str, bytes, dict[str, str]], None]


class RelayError(Exception):
    pass


def github_signature_ok(secret: str, body: bytes, header: str | None) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header or "")


def failed_run(kind: str, payload: dict[str, Any]) -> bool:
    run = payload.get("workflow_run") or {}
    return kind == "workflow_run" and payload.get("action") == "completed" and run.get("conclusion") in FAILED


def incident(payload: dict[str, Any]) -> dict[str, Any]:
    """The AWS DevOps Agent incident for a failed workflow_run delivery."""
    run, repository = payload["workflow_run"], payload["repository"]
    repo, branch, sha = repository["name"], run.get("head_branch") or "", run.get("head_sha") or ""
    attempt = run.get("run_attempt") or 1
    commit = ((run.get("head_commit") or {}).get("message") or "").split("\n", 1)[0]
    return {
        "eventType": "incident",
        "incidentId": f"github-{run['id']}-{attempt}",
        "action": "created",
        "priority": "HIGH" if branch == repository.get("default_branch") else "MEDIUM",
        "title": f"{run['name']} failed on {branch} in {repo}",
        "description": "\n".join([
            f"GitHub Actions run {run['html_url']} ended with {run['conclusion']}.",
            f"Commit {sha[:7]}: {commit}",
            f"Started by {(run.get('actor') or {}).get('login', 'unknown')} on {run.get('event', 'unknown')}.",
        ]),
        "timestamp": run.get("updated_at") or "",
        "service": repo,
        "data": {"metadata": {
            "repo": repo, "workflow": run["name"], "run_id": run["id"], "run_attempt": attempt,
            "branch": branch, "sha": sha, "url": run["html_url"],
        }},
    }


def signature(secret: str, timestamp: str, body: str) -> str:
    """AWS DevOps Agent's HMAC: the secret as given (not base64-decoded) over "<timestamp>:<body>"."""
    digest = hmac.new(secret.encode(), f"{timestamp}:{body}".encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def signed_headers(secret: str, body: str, now: datetime.datetime) -> dict[str, str]:
    timestamp = now.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {
        "Content-Type": "application/json",
        "x-amzn-event-timestamp": timestamp,
        "x-amzn-event-signature": signature(secret, timestamp, body),
    }


def send(url: str, secret: str, event: dict[str, Any], post: HttpPost, now: datetime.datetime) -> None:
    body = json.dumps(event)
    post(url, body.encode(), signed_headers(secret, body, now))


def http_post(url: str, body: bytes, headers: dict[str, str]) -> None:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS):  # noqa: S310 (the webhook URL AWS gave)
            pass
    except urllib.error.HTTPError as exc:
        raise RelayError(f"AWS DevOps Agent answered {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RelayError("AWS DevOps Agent could not be reached") from exc
