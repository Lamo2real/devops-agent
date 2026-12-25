"""GitHub for the fixer: read files and open a pull request, nothing else.

The credential is the customer's own, kept in Secrets Manager:
  {"app_id": "123", "private_key": "-----BEGIN RSA PRIVATE KEY-----..."}   GitHub App (preferred)
  {"token": "github_pat_..."}                                             fine-grained token
The App asks GitHub for a token limited to the one repository and to contents and
pull requests. Every write goes to a branch named devops-agent/fix-*; a write to any
other ref, the default branch above all, raises before it reaches GitHub.

With read_only=True (code_reader.py) the App asks for contents: read alone, and nothing
but GET is ever sent, also with a stored token that could do more.

No third-party packages: the App's JWT is signed with RS256 in plain Python.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPException
from typing import Any

LOG = logging.getLogger(__name__)

API = "https://api.github.com"
FIX_BRANCH = re.compile(r"^devops-agent/fix-[A-Za-z0-9._-]{1,80}$")
REPO = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")


SYMLINK = "120000"  # the mode git gives one
FILE_MODES = ("100644", "100755")


class GitHubError(Exception):
    """GitHub said no; the message is safe to show to the repository's owner."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


# --- RS256 without third-party packages ------------------------------------------------

def _der(data: bytes, pos: int) -> tuple[int, int, int]:
    """(tag, start of value, end of value) of the DER element at pos."""
    tag = data[pos]
    length = data[pos + 1]
    pos += 2
    if length & 0x80:
        count = length & 0x7F
        length = int.from_bytes(data[pos:pos + count], "big")
        pos += count
    return tag, pos, pos + length


def _ints(data: bytes, start: int, end: int) -> list[int]:
    out, pos = [], start
    while pos < end:
        tag, a, b = _der(data, pos)
        if tag == 0x02:
            out.append(int.from_bytes(data[a:b], "big"))
        pos = b
    return out


PEM_BODY = re.compile(r"-----BEGIN [A-Z ]+-----(.*?)-----END ", re.S)


def rsa_key(pem: str) -> tuple[int, int]:
    """(n, d) from a PKCS#1 ('RSA PRIVATE KEY', what GitHub hands out) or PKCS#8 PEM."""
    try:
        return _rsa_key(pem)
    except (ValueError, IndexError, TypeError) as exc:  # binascii.Error is a ValueError
        raise GitHubError("the GitHub App private key could not be read") from exc


def _rsa_key(pem: str) -> tuple[int, int]:
    # Accept a key pasted with literal "\n" in place of line breaks.
    match = PEM_BODY.search(pem.replace("\\n", "\n"))
    if not match:
        raise GitHubError("the GitHub App private key is not a PEM private key")
    data = base64.b64decode("".join(match.group(1).split()), validate=True)
    tag, start, end = _der(data, 0)
    if tag != 0x30:
        raise GitHubError("the GitHub App private key is not a PEM private key")
    # PKCS#8: version, algorithm, OCTET STRING holding the PKCS#1 key.
    first_tag, a, b = _der(data, start)
    second_tag, c, d_end = _der(data, b)
    if second_tag == 0x30:
        third_tag, e, f = _der(data, d_end)
        if third_tag != 0x04:
            raise GitHubError("the GitHub App private key is not an RSA key")
        data, start, end = data[e:f], *_der(data[e:f], 0)[1:]
    values = _ints(data, start, end)
    if len(values) < 4:
        raise GitHubError("the GitHub App private key could not be read")
    return values[1], values[3]  # version, n, e, d, ...


SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


def rs256(message: bytes, n: int, d: int) -> bytes:
    size = (n.bit_length() + 7) // 8
    digest = SHA256_PREFIX + hashlib.sha256(message).digest()
    padded = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return pow(int.from_bytes(padded, "big"), d, n).to_bytes(size, "big")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt(app_id: str, pem: str, now: float | None = None) -> str:
    now = int(now if now is not None else time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}, separators=(",", ":")).encode())
    n, d = rsa_key(pem)
    signing_input = f"{header}.{claims}".encode()
    return f"{header}.{claims}.{_b64url(rs256(signing_input, n, d))}"


# --- HTTP ---------------------------------------------------------------------------------

def http(method: str, url: str, token: str, body: Any = None, auth: str = "Bearer") -> Any:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"{auth} {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "devops-agent-fixer",
        **({"Content-Type": "application/json"} if data else {}),
    })
    unsendable = False
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - fixed https host
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read() or b"{}").get("message", "")
        except (ValueError, OSError, HTTPException):  # not JSON, or cut off: the status says enough
            pass
        # GitHub says "slow down" with 403 as well as 429; only a real 403 is about permissions.
        headers = exc.headers or {}
        slow_down = exc.code == 403 and (headers.get("Retry-After") or headers.get("X-RateLimit-Remaining") == "0"
                                         or "rate limit" in str(detail).lower())
        raise GitHubError(f"GitHub answered {exc.code} to {method} {urllib.parse.urlparse(url).path}: {detail}".strip(),
                          429 if slow_down else exc.code) from None
    except (OSError, HTTPException) as exc:  # URLError, time-outs, dropped connections
        raise GitHubError(f"GitHub could not be reached: {exc}") from None
    except json.JSONDecodeError:
        raise GitHubError("GitHub's answer could not be read", 502) from None
    except ValueError:  # Python refused the header, and its message shows the token
        unsendable = True
    if unsendable:  # raised here, so that no log can print that message with this one
        raise GitHubError("the GitHub key in the secret has a line break or another character that cannot be sent")


def _only_get(call: Any) -> Any:
    def get(method: str, *args: Any) -> Any:
        if method != "GET":
            raise GitHubError("this key may only read")
        return call(method, *args)
    return get


# --- the repository ------------------------------------------------------------------------

class Repo:
    """One repository, through a token limited to it."""

    refused = False  # did GitHub say no to the last change of auto-merge? Not when it was only busy

    def __init__(self, full_name: str, token: str, call: Any = None, read_only: bool = False):
        if not REPO.match(full_name):
            raise GitHubError(f"not a repository name: {full_name!r}")
        self.full_name = full_name
        self.token = token
        self._call = _only_get(call or http) if read_only else call or http
        self.base = f"{API}/repos/{full_name}"

    @classmethod
    def connect(cls, full_name: str, secret: dict[str, Any], call: Any = None, read_only: bool = False) -> "Repo":
        call = call or http
        if secret.get("token"):
            return cls(full_name, str(secret["token"]).strip(), call, read_only)
        if not (secret.get("app_id") and secret.get("private_key")):
            raise GitHubError("the GitHub secret has neither app_id and private_key nor token")
        jwt = app_jwt(str(secret["app_id"]), str(secret["private_key"]))
        installation = secret.get("installation_id") or call(
            "GET", f"{API}/repos/{full_name}/installation", jwt)["id"]
        name = full_name.split("/", 1)[1]
        token = call("POST", f"{API}/app/installations/{installation}/access_tokens", jwt, {
            "repositories": [name],
            "permissions": {"contents": "read"} if read_only else {"contents": "write", "pull_requests": "write"},
        })["token"]
        return cls(full_name, token, call, read_only)

    def api(self, method: str, path: str, body: Any = None) -> Any:
        return self._call(method, f"{self.base}{path}", self.token, body)

    def default_branch(self) -> tuple[str, str]:
        """(name, head commit sha)."""
        name = self.api("GET", "")["default_branch"]
        sha = self.api("GET", f"/git/ref/heads/{urllib.parse.quote(name)}")["object"]["sha"]
        return name, sha

    def read(self, path: str, ref: str) -> tuple[str, str] | None:
        """(text, mode) of a file at a commit, or None when it does not exist."""
        try:
            item = self.api("GET", f"/contents/{urllib.parse.quote(path)}?ref={ref}")
        except GitHubError as exc:
            if exc.status == 404:
                return None
            raise
        if not isinstance(item, dict) or item.get("type") != "file":
            return None
        if item.get("encoding") != "base64" or item.get("content") is None:
            raise GitHubError(f"{path} is too large to change automatically")
        try:
            text = base64.b64decode(item["content"]).decode("utf-8")
        except UnicodeDecodeError:
            raise GitHubError(f"{path} is not a text file") from None
        mode = self._mode(path, ref)
        if mode == SYMLINK:  # GitHub shows the text of the file it points to; writing it here would replace the link
            raise GitHubError(f"{path} is a link to another file")
        return text, mode

    def paths(self, commit: str) -> tuple[list[str], bool]:
        """(every file at a commit, did GitHub leave some out). Without links and submodules."""
        tree = self.api("GET", f"/git/trees/{commit}?recursive=1")
        return [e["path"] for e in tree.get("tree", []) if e.get("mode") in FILE_MODES], bool(tree.get("truncated"))

    def _mode(self, path: str, ref: str) -> str:
        tree = self.api("GET", f"/git/commits/{ref}")["tree"]["sha"]
        parts = path.split("/")
        for i, part in enumerate(parts):
            entries = self.api("GET", f"/git/trees/{tree}").get("tree", [])
            entry = next((e for e in entries if e.get("path") == part), None)
            if entry is None:
                return "100644"
            if i == len(parts) - 1:
                return entry["mode"] if entry.get("mode") in ("100644", "100755", SYMLINK) else "100644"
            tree = entry["sha"]
        return "100644"

    def find_pull(self, branch: str) -> dict[str, Any] | None:
        owner = self.full_name.split("/", 1)[0]
        pulls = self.api("GET", f"/pulls?state=all&head={urllib.parse.quote(f'{owner}:{branch}')}")
        return pulls[0] if pulls else None

    def pull(self, number: int) -> dict[str, Any]:
        return self.api("GET", f"/pulls/{int(number)}")

    def propose(self, branch: str, base: str, base_sha: str, files: dict[str, tuple[str, str]],
                message: str, title: str, body: str) -> dict[str, Any]:
        """Commit files ({path: (text, mode)}) on a new fix branch from base_sha and open a
        pull request to base. If the branch already has a pull request, that one is returned."""
        if not FIX_BRANCH.match(branch):
            raise GitHubError(f"refusing to write to {branch!r}: only devops-agent/fix-* branches")
        existing = self.find_pull(branch)
        if existing:
            return existing
        commit = self.api("GET", f"/git/commits/{base_sha}")
        tree = self.api("POST", "/git/trees", {
            "base_tree": commit["tree"]["sha"],
            "tree": [{"path": p, "mode": mode, "type": "blob", "content": text} for p, (text, mode) in sorted(files.items())],
        })
        new = self.api("POST", "/git/commits", {"message": message, "tree": tree["sha"], "parents": [base_sha]})
        self._create_branch(branch, new["sha"])
        return self.api("POST", "/pulls", {"title": title[:250], "head": branch, "base": base, "body": body,
                                           "maintainer_can_modify": True})

    def _create_branch(self, branch: str, sha: str) -> None:
        # The only call in this module that writes a ref.
        if not FIX_BRANCH.match(branch):
            raise GitHubError(f"refusing to write to {branch!r}")
        try:
            self.api("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})
        except GitHubError as exc:
            if exc.status != 422:  # 422: it exists already (a run cut off before the pull request)
                raise
            self.api("PATCH", f"/git/refs/heads/{branch}", {"sha": sha, "force": True})

    def stop_auto_merge(self, pull: dict[str, Any]) -> bool:
        """Take that back: the pull request waits for a person. False when it is still on, or we cannot know."""
        query = "mutation($id: ID!) { disablePullRequestAutoMerge(input: {pullRequestId: $id}) { clientMutationId } }"
        if self._mutate(query, pull, "turned off"):
            return True
        try:  # another run may have turned it off a moment ago, or the answer got lost
            now = self.pull(pull["number"])
        except GitHubError:
            LOG.warning("could not see if %s still merges by itself", pull.get("html_url"), exc_info=True)
            return False
        return "auto_merge" in now and not now["auto_merge"]

    @staticmethod
    def merges_by_us(pull: dict[str, Any], asked: bool) -> bool:
        """Is auto-merge on because this credential turned it on? It also opened the pull request. When
        GitHub does not say who did, it counts as ours; what a person turned on stays theirs. With a person's
        token both have the same name, so then it is ours only when we asked for it."""
        on = pull.get("auto_merge")
        who = (on or {}).get("enabled_by") or {}
        login = str(who.get("login") or "")
        if not on or (login and login != (pull.get("user") or {}).get("login")):
            return False
        return asked or not login or who.get("type") == "Bot" or login.endswith("[bot]")

    def auto_merge(self, pull: dict[str, Any]) -> bool | None:
        """Ask GitHub to merge the pull request once the required checks pass. False when
        the repository does not allow it (no branch protection, or auto-merge off), None when we cannot know."""
        on = None
        for method in self._merge_methods():  # a branch rule may allow fewer ways than the repository
            on = self._mutate("mutation($id: ID!) { enablePullRequestAutoMerge(input: {pullRequestId: $id, mergeMethod: %s}) "
                              "{ clientMutationId } }" % method, pull, "turned on")
            if not self.refused:
                break
        if on is None:
            try:
                on = bool(self.pull(pull["number"]).get("auto_merge"))
            except GitHubError:
                LOG.warning("could not see if %s merges by itself", pull.get("html_url"), exc_info=True)
        return on

    def _merge_methods(self) -> list[str]:
        """The ways of merging that the repository allows, the best first. Squash when GitHub does not say."""
        try:
            allowed = self.api("GET", "")
        except GitHubError:
            LOG.warning("could not see how %s merges", self.full_name, exc_info=True)
            return ["SQUASH"]
        ways = {"SQUASH": allowed.get("allow_squash_merge", True), "MERGE": allowed.get("allow_merge_commit"),
                "REBASE": allowed.get("allow_rebase_merge")}
        return [method for method, on in ways.items() if on] or ["SQUASH"]

    def _mutate(self, query: str, pull: dict[str, Any], what: str) -> bool | None:
        """True: done. False: not done. None: no answer, so it may be done or not. refused: GitHub does not allow it."""
        self.refused = False
        try:
            out = self._call("POST", f"{API}/graphql", self.token, {"query": query, "variables": {"id": pull["node_id"]}})
        except GitHubError as exc:
            LOG.warning("auto-merge could not be %s for %s", what, pull.get("html_url"), exc_info=True)
            return None if not exc.status or exc.status >= 500 else False
        if out.get("errors"):
            LOG.warning("auto-merge not %s for %s: %s", what, pull.get("html_url"), out["errors"])
            self.refused = not any(e.get("type") == "RATE_LIMITED" for e in out["errors"])
            return False
        return True
