#!/usr/bin/env python3
"""Fetch the pinned AWS DevOps Agent release, and propose upgrades.

    python3 scripts/release.py fetch [--dest .release]
        Download the release named in VERSION, check its sha256, unpack it into
        --dest and copy project.env next to it. Skips the download when --dest
        already holds that release.

    python3 scripts/release.py check [--out .upgrade]
        Look for a newer release. Prints the plan as JSON (empty object when up
        to date) and writes it to --out/plan.json, with --out/pr-body.md,
        --out/VERSION and the starter files to write under --out/starter/:
          version, level (patch|minor|major), bootstrap_required, auto_merge,
          labels, branch, title, starter_files, removed_files, edited_files,
          outdated_files, left_out_files
        HAS_PR_TOKEN=true says the pull request may change workflow files.

    python3 scripts/release.py open-pr [--out .upgrade]
        Open the upgrade pull request that `check` planned (git and gh CLI).
        Does nothing when a pull request for that release exists already
        (open, merged or closed), and closes older upgrade pull requests.

VERSION (key=value):
    repository=<owner>/<repo>   where the releases are published
    version=vX.Y.Z              the release this repository deploys
    sha256=<hex>                checksum of devops-agent-vX.Y.Z.tar.gz

Tokens: DEVOPS_AGENT_RELEASE_TOKEN, else GH_TOKEN or GITHUB_TOKEN, else
`gh auth token`. A public release repository needs none (they only lift the
API rate limit).

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Iterable

ROOT = Path(__file__).resolve().parent.parent
VERSION_RE = re.compile(r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
API = "https://api.github.com"
MARKER = ".release-version"

# fetch(url, accept) -> bytes. Replaced in tests.
Fetcher = Callable[[str, str], bytes]
# run(command) -> stdout, raises CalledProcessError. Replaced in tests.
Runner = Callable[[list[str]], str]
# Starter files: {path: (content, mode)}.
Files = dict[str, tuple[bytes, int]]

WORKFLOWS = ".github/workflows/"
LABELS = {
    "upgrade": ("0e8a16", "AWS DevOps Agent release upgrade"),
    "upgrade:patch": ("c2e0c6", "Patch release"),
    "upgrade:minor": ("fbca04", "Minor release"),
    "upgrade:major": ("d93f0b", "Major release"),
    "auto-merge": ("0e8a16", "Merges itself when the checks pass"),
    "needs-review": ("fbca04", "Waits for a review"),
    "needs-bootstrap": ("b60205", "AWS admin runs make bootstrap, then removes this label"),
}
MERGES_ITSELF = "Patch release without bootstrap changes: merges by itself once the checks pass."
# The check that `make github-setup` requires on the production branch (starter/Makefile).
REQUIRED_CHECK = "Verify release"
BOT = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")


class ReleaseError(Exception):
    pass


# --- VERSION ---------------------------------------------------------------


def read_version_file(path: Path) -> dict[str, str]:
    if not path.exists():
        raise ReleaseError(f"{path.name} not found")
    values = {}
    for lineno, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ReleaseError(f"{path.name} line {lineno}: expected key=value")
        key, value = (s.strip() for s in line.split("=", 1))
        values[key] = value
    for key in ("repository", "version"):
        if not values.get(key):
            raise ReleaseError(f"{path.name}: {key}= is missing")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", values["repository"]):
        raise ReleaseError(f"{path.name}: repository must be owner/name")
    parse(values["version"])
    if values.get("sha256") and not re.fullmatch(r"[0-9a-f]{64}", values["sha256"]):
        raise ReleaseError(f"{path.name}: sha256 must be 64 lowercase hex characters")
    return values


def pin(text: str, version: str, sha256: str) -> str:
    """VERSION text with version= and sha256= replaced, comments kept."""
    out, seen = [], set()
    for line in text.splitlines():
        key = line.split("=", 1)[0].strip()
        if "=" in line and key in ("version", "sha256") and not line.lstrip().startswith("#"):
            line = f"{key}={version if key == 'version' else sha256}"
            seen.add(key)
        out.append(line)
    for key, value in (("version", version), ("sha256", sha256)):
        if key not in seen:
            out.append(f"{key}={value}")
    return "\n".join(out) + "\n"


def parse(version: str) -> tuple[int, int, int]:
    m = VERSION_RE.match(version)
    if not m:
        raise ReleaseError(f"{version!r} is not a release version like v1.2.3")
    return tuple(int(x) for x in m.groups())  # type: ignore[return-value]


def level(current: str, target: str) -> str:
    a, b = parse(current), parse(target)
    if b[0] != a[0]:
        return "major"
    if b[1] != a[1]:
        return "minor"
    return "patch"


# --- GitHub ------------------------------------------------------------------


def token() -> str | None:
    for name in ("DEVOPS_AGENT_RELEASE_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def http_fetcher(tok: str | None) -> Fetcher:
    def fetch(url: str, accept: str) -> bytes:
        req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "devops-agent-starter"})
        if tok:
            req.add_header("Authorization", f"Bearer {tok}")
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            hint = " (private repository? set DEVOPS_AGENT_RELEASE_TOKEN)" if exc.code in (401, 403, 404) else ""
            raise ReleaseError(f"GET {url}: HTTP {exc.code}{hint}") from None
        except urllib.error.URLError as exc:
            raise ReleaseError(f"GET {url}: {exc.reason}") from None

    return fetch


def get_json(fetch: Fetcher, url: str):
    return json.loads(fetch(url, "application/vnd.github+json"))


def release_by_tag(fetch: Fetcher, repo: str, tag: str) -> dict:
    return get_json(fetch, f"{API}/repos/{repo}/releases/tags/{tag}")


def list_releases(fetch: Fetcher, repo: str) -> list[dict]:
    """Published, non-prerelease releases with a vX.Y.Z tag, newest first."""
    releases = []
    for page in range(1, 11):
        batch = get_json(fetch, f"{API}/repos/{repo}/releases?per_page=100&page={page}")
        releases += batch
        if len(batch) < 100:
            break
    keep = [
        r for r in releases if not r.get("draft") and not r.get("prerelease") and VERSION_RE.match(r.get("tag_name", ""))
    ]
    return sorted(keep, key=lambda r: parse(r["tag_name"]), reverse=True)


def asset(fetch: Fetcher, release: dict, name: str, required: bool = True) -> bytes | None:
    for a in release.get("assets", []):
        if a.get("name") == name:
            # The API URL works for private repositories too (browser URLs do not).
            return fetch(a["url"], "application/octet-stream")
    if required:
        raise ReleaseError(f"release {release.get('tag_name')} has no asset {name}")
    return None


def bundle_name(version: str) -> str:
    return f"devops-agent-{version}.tar.gz"


def manifest(fetch: Fetcher, release: dict) -> dict | None:
    data = asset(fetch, release, "release.json", required=False)
    return json.loads(data) if data else None


# --- fetch -------------------------------------------------------------------


def verify(data: bytes, version: str, pinned: str | None, published: bytes | None) -> str:
    digest = hashlib.sha256(data).hexdigest()
    if published is not None:
        expected = published.decode().split()[0] if published.strip() else ""
        if expected != digest:
            raise ReleaseError(f"{bundle_name(version)}: sha256 {digest} does not match the release's .sha256 ({expected})")
    if pinned and pinned != digest:
        raise ReleaseError(f"{bundle_name(version)}: sha256 {digest} does not match sha256= in VERSION ({pinned})")
    if not pinned and published is None:
        raise ReleaseError(f"{bundle_name(version)}: no checksum to verify against")
    return digest


def member_path(m: tarfile.TarInfo, prefix: str, archive: str) -> str:
    """The member's path below prefix; refuses anything that could escape it."""
    if not m.name.startswith(prefix) or ".." in Path(m.name).parts or not (m.isfile() or m.isdir()):
        raise ReleaseError(f"unexpected entry in {archive}: {m.name}")
    return m.name[len(prefix):]


def unpack(data: bytes, dest: Path, version: str) -> None:
    prefix = f"devops-agent-{version}/"
    tmp = dest.with_name(dest.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = []
        for m in tar.getmembers():
            m.name = member_path(m, prefix, "the release bundle")
            if m.name:
                members.append(m)
        try:
            tar.extractall(tmp, members=members, filter="data")
        except TypeError:  # Python before 3.12 without the filter backport; names are checked above
            tar.extractall(tmp, members=members)
    # Keep the bootstrap's local state from a first run that stopped before it
    # moved the state to S3 (scripts/bootstrap.sh picks it up again).
    if dest.exists():
        for keep in ("terraform/bootstrap/terraform.tfstate", "terraform/bootstrap/backend_override.tf"):
            old = dest / keep
            if old.exists():
                (tmp / keep).parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(old), str(tmp / keep))
        shutil.rmtree(dest)
    tmp.rename(dest)


def fetch_release(root: Path, dest: Path, fetch: Fetcher) -> str:
    pinned = read_version_file(root / "VERSION")
    version, repo = pinned["version"], pinned["repository"]
    marker = dest / MARKER
    want = f"{repo} {version} {pinned.get('sha256', '')}".strip()
    if not (marker.exists() and marker.read_text().strip() == want):
        release = release_by_tag(fetch, repo, version)
        data = asset(fetch, release, bundle_name(version))
        published = asset(fetch, release, bundle_name(version) + ".sha256", required=False)
        verify(data, version, pinned.get("sha256"), published)
        unpack(data, dest, version)
        marker.write_text(want + "\n")
        print(f"fetched {repo} {version} into {dest}", file=sys.stderr)
    else:
        print(f"{dest} already holds {version}", file=sys.stderr)
    env = root / "project.env"
    if env.exists():
        shutil.copyfile(env, dest / "project.env")
    else:
        # Never run with a copy left over from an earlier checkout.
        (dest / "project.env").unlink(missing_ok=True)
    return version


# --- check -------------------------------------------------------------------


def starter_name(version: str) -> str:
    return f"devops-agent-starter-{version}.tar.gz"


def starter_archive(fetch: Fetcher, release: dict) -> Files | None:
    """The release's starter files, VERSION left out; None for a release
    published without a starter archive."""
    name = starter_name(release["tag_name"])
    data = asset(fetch, release, name, required=False)
    if data is None:
        return None
    prefix = name.removesuffix(".tar.gz") + "/"
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            path = member_path(m, prefix, name)
            if m.isfile() and path != "VERSION":
                files[path] = (tar.extractfile(m).read(), m.mode)
    return files


def read_local(root: Path, path: str) -> bytes | None:
    here = root / path
    return here.read_bytes() if here.is_file() else None


def starter_changes(root: Path, target: Files, pinned: Files | None) -> tuple[Files, list[str], list[str]]:
    """What the upgrade changes in this repository's starter files:
    (files to write, files to delete, which of those differ here from the
    pinned release's starter).

    With the pinned starter known, only files the release changed are
    touched, so an edit to a file the release left alone stays. Without it,
    every file that differs from the target starter is written."""
    if pinned is None:
        changed = {path: f for path, f in target.items() if read_local(root, path) != f[0]}
        return changed, [], []
    changed = {
        path: (data, mode) for path, (data, mode) in target.items()
        if (path not in pinned or pinned[path][0] != data) and read_local(root, path) != data
    }
    removed = sorted(path for path in pinned if path not in target and read_local(root, path) is not None)

    def differs_here(path: str) -> bool:
        local = read_local(root, path)
        return local is not None and (path not in pinned or local != pinned[path][0])

    return changed, removed, sorted(filter(differs_here, [*changed, *removed]))


def outdated_copies(root: Path, paths: list[str], older: Iterable[Files | None]) -> list[str]:
    """Those of paths whose copy here is an older release's starter file
    (an earlier upgrade left it out), rather than an edit made here.
    `older` yields starters newest first."""
    left = {path: read_local(root, path) for path in paths}
    found = []
    for starter in older:
        if not left:
            break
        for path, local in list(left.items()):
            if starter and path in starter and starter[path][0] == local:
                found.append(path)
                del left[path]
    return sorted(found)


def check_upgrade(root: Path, fetch: Fetcher, has_pr_token: bool = True) -> tuple[dict, str, str, Files]:
    """Return (plan, pr body, new VERSION text, starter files to write);
    plan is {} when up to date. Without has_pr_token the pull request cannot
    change workflow files: they are left out and listed for a person to copy.
    Its checks do not start by themselves either, so it never auto-merges."""
    version_text = (root / "VERSION").read_text()
    pinned = read_version_file(root / "VERSION")
    current, repo = pinned["version"], pinned["repository"]
    releases = list_releases(fetch, repo)
    newer = [r for r in releases if parse(r["tag_name"]) > parse(current)]
    if not newer:
        return {}, "", version_text, {}
    target = newer[0]
    new = target["tag_name"]
    lvl = level(current, new)

    published = asset(fetch, target, bundle_name(new) + ".sha256")
    sha256 = published.decode().split()[0]
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ReleaseError(f"{new}: unreadable .sha256 asset")

    # Bootstrap: compare the bootstrap stack's digest of the pinned release with
    # the target's. Unknown (no manifest, or the pinned release is gone) counts
    # as required: re-running the bootstrap is safe, skipping it is not.
    target_manifest = manifest(fetch, target)
    current_release = next((r for r in releases if r["tag_name"] == current), None)
    current_manifest = manifest(fetch, current_release) if current_release else None
    reasons = []
    if not target_manifest or not current_manifest:
        reasons.append(f"the bootstrap digest of {current} or {new} is not published")
    elif target_manifest.get("bootstrap_digest") != current_manifest.get("bootstrap_digest"):
        reasons.append(f"the bootstrap stack changed between {current} and {new}")
    changed_in = [r["tag_name"] for r in newer if (manifest(fetch, r) or {}).get("bootstrap_changed")]
    if changed_in:
        reasons.append("release notes of " + ", ".join(sorted(changed_in, key=parse)) + " say so")
    bootstrap = bool(reasons)
    # AWS turns each Claude model on separately: an administrator does that before the new one is used.
    help_model = any((manifest(fetch, r) or {}).get("help_model_changed") for r in newer)

    changed, removed, differs, outdated = {}, [], [], []
    target_starter = starter_archive(fetch, target)
    if target_starter:
        pinned_starter = starter_archive(fetch, current_release) if current_release else None
        changed, removed, differs = starter_changes(root, target_starter, pinned_starter)
        if differs:
            older = (starter_archive(fetch, r) for r in releases if parse(r["tag_name"]) < parse(current))
            outdated = outdated_copies(root, differs, older)
    edited = [path for path in differs if path not in outdated]
    left_out = [] if has_pr_token else sorted(p for p in [*changed, *removed] if p.startswith(WORKFLOWS))
    # Without the token the checks do not start, so auto-merge would wait forever.
    auto_merge = lvl == "patch" and not bootstrap and not help_model and not edited and has_pr_token

    labels = ["upgrade", f"upgrade:{lvl}"]
    labels.append("needs-bootstrap" if bootstrap else ("auto-merge" if auto_merge else "needs-review"))
    plan = {
        "current": current,
        "version": new,
        "level": lvl,
        "bootstrap_required": bootstrap,
        "help_model_changed": help_model,
        "auto_merge": auto_merge,
        "labels": labels,
        "branch": f"upgrade/devops-agent-{new}",
        "title": f"Upgrade AWS DevOps Agent to {new} ({lvl})"
        + (" — run the bootstrap first" if bootstrap else ""),
        "starter_files": sorted(changed),
        "removed_files": removed,
        "edited_files": edited,
        "outdated_files": outdated,
        "left_out_files": left_out,
    }
    return plan, pr_body(plan, repo, newer, reasons, has_pr_token), pin(version_text, new, sha256), changed


def pr_body(plan: dict, repo: str, newer: list[dict], reasons: list[str], has_pr_token: bool = True) -> str:
    cur, new = plan["current"], plan["version"]
    lines = [f"Upgrades the deployed release from **{cur}** to **{new}** ({plan['level']}).", ""]
    if plan["left_out_files"]:
        lines += [
            "> [!WARNING]",
            "> **Some workflow files are not part of this pull request.** Changing them needs the",
            "> `UPGRADE_PR_TOKEN` secret (with *Workflows: read and write*). Before merging, make these",
            f"> changes on this branch from `{starter_name(new)}` of the release:",
            ">",
            *(f"> - `{p}`: " + ("delete it" if p in plan["removed_files"] else "copy it from the archive")
              for p in plan["left_out_files"]),
            "",
        ]
    if plan["help_model_changed"] and not plan["bootstrap_required"]:  # the full bootstrap does this step too
        lines += [
            "> [!IMPORTANT]",
            "> **Help can use another Claude model from this version on.** The release notes below name the settings.",
            "> Is one of them yours? Then the AWS administrator turns the new model on before this is merged,",
            "> from a clone of this repository, with admin credentials for the account:",
            ">",
            "> ```bash",
            f"> git fetch && git checkout {plan['branch']}",
            "> make pull-env    # only if project.env is not committed",
            "> AWS_PROFILE=customer-admin make bootstrap ONLY=help-models",
            "> ```",
            ">",
            "> Merging first stops Help until this is done; everything else works. Without",
            "> `ASSISTANT_ENABLED=true` there is nothing to do: just merge.",
            "",
        ]
    if plan["bootstrap_required"]:
        lines += [
            "> [!IMPORTANT]",
            "> **The AWS administrator must run the bootstrap again before this is merged**",
            f"> ({'; '.join(reasons)}).",
            "> From a clone of this repository, with admin credentials for the account:",
            ">",
            "> ```bash",
            f"> git fetch && git checkout {plan['branch']}",
            "> make pull-env    # only if project.env is not committed",
            "> AWS_PROFILE=customer-admin make bootstrap",
            "> ```",
            ">",
            "> Merging first makes the deploy fail with AccessDenied on the new resources.",
            "> This pull request never auto-merges.",
            "",
        ]
    elif plan["auto_merge"]:
        lines += [MERGES_ITSELF, ""]
    elif plan["left_out_files"]:
        lines += ["Waits for review: make the workflow changes listed above, then merge.", ""]
    elif not has_pr_token:
        lines += ["Waits for review: this repository has no `UPGRADE_PR_TOKEN` secret, so the checks do not start by "
                  "themselves. Close and reopen this pull request to start them, then merge.", ""]
    elif plan["edited_files"]:
        lines += ["This pull request replaces files that were edited in this repository: review it, then merge.", ""]
    else:
        lines += [f"{plan['level'].capitalize()} release: review the notes below, then merge to deploy.", ""]
    lines += [f"Merging deploys {new} through the deploy workflow. To go back, revert this pull request.", ""]
    if plan["starter_files"] or plan["removed_files"]:
        lines += ["## Starter files", "", f"The {new} starter changed these files:", ""]
        for path in sorted([*plan["starter_files"], *plan["removed_files"]]):
            note = "removed" if path in plan["removed_files"] else "updated"
            if path in plan["edited_files"]:
                note += ", edited here: the edit is lost, carry it over if you still need it"
            elif path in plan["outdated_files"]:
                note += ", the copy here was from an older release"
            lines.append(f"- `{path}` ({note})")
        lines.append("")
    lines += ["## Release notes", ""]
    for r in newer:
        if parse(r["tag_name"]) > parse(new):
            continue
        body = (r.get("body") or "").strip() or "_No notes._"
        lines += [f"### [{r['tag_name']}](https://github.com/{repo}/releases/tag/{r['tag_name']})", "", body, ""]
    text = "\n".join(lines)
    limit = 60000  # GitHub's PR body limit is 65536 characters
    if len(text) > limit:
        text = text[:limit] + f"\n\n_Truncated: see https://github.com/{repo}/releases_\n"
    return text


# --- open-pr -------------------------------------------------------------------


def run_command(command: list[str]) -> str:
    return subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True).stdout


def write_plan(out: Path, plan: dict, body: str, version_text: str, files: Files) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "plan.json").write_text(json.dumps(plan) + "\n")
    if not plan:
        return
    (out / "pr-body.md").write_text(body)
    (out / "VERSION").write_text(version_text)
    for path, (data, mode) in files.items():
        target = out / "starter" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode & 0o777)


def check_is_required(base: str, run: Runner) -> bool:
    """Whether a ruleset makes REQUIRED_CHECK required on the base branch. Without it,
    `gh pr merge --auto` merges at once, before any check has run."""
    try:
        rules = json.loads(run(["gh", "api", "repos/{owner}/{repo}/rules/branches/"
                                + urllib.parse.quote(base, safe="") + "?per_page=100"]))
    except (subprocess.CalledProcessError, ValueError):
        return False
    return any(
        check.get("context") == REQUIRED_CHECK
        for rule in rules if rule.get("type") == "required_status_checks"
        for check in rule["parameters"]["required_status_checks"]
    )


def leave_to_a_person(url: str, body_file: Path, why: str, run: Runner) -> None:
    """The pull request promised to merge by itself, and it will not. Say so where people look."""
    note = (f"**This update does not merge by itself:** {why} Wait until the check {REQUIRED_CHECK!r} is green, "
            "then merge it yourself. Run `make github-setup` once, and the next updates merge by themselves again.")
    print(f"::warning::auto-merge is left off: {why} Run make github-setup, and merge this one by hand.",
          file=sys.stderr)
    body_file.write_text(body_file.read_text().replace(MERGES_ITSELF, note, 1))
    run(["gh", "pr", "edit", url, "--body-file", str(body_file),
         "--remove-label", "auto-merge", "--add-label", "needs-review"])
    run(["gh", "pr", "comment", url, "--body", note])


def open_pr(root: Path, out: Path, base: str, has_pr_token: bool, run: Runner) -> str | None:
    """Open the planned upgrade pull request; return its URL, or None when
    there is nothing to open."""
    plan = json.loads((out / "plan.json").read_text())
    if not plan:
        print("up to date: nothing to open", file=sys.stderr)
        return None
    branch = plan["branch"]
    if json.loads(run(["gh", "pr", "list", "--head", branch, "--state", "all", "--json", "number"])):
        print(f"a pull request for {plan['version']} exists already (open, merged or closed): nothing to do",
              file=sys.stderr)
        return None

    for name, (color, description) in LABELS.items():
        run(["gh", "label", "create", name, "--color", color, "--description", description, "--force"])

    run(["git", "switch", "-c", branch])
    shutil.copyfile(out / "VERSION", root / "VERSION")
    paths = ["VERSION"]
    for path in plan["starter_files"]:
        if path not in plan["left_out_files"]:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(out / "starter" / path, root / path)
            paths.append(path)
    for path in plan["removed_files"]:
        if path not in plan["left_out_files"]:
            (root / path).unlink()
            paths.append(path)
    run(["git", "add", "--all", "--", *paths])
    run(["git", "-c", f"user.name={BOT[0]}", "-c", f"user.email={BOT[1]}", "commit", "-m", plan["title"]])
    run(["git", "push", "--force", "origin", branch])
    url = run([
        "gh", "pr", "create", "--base", base, "--head", branch, "--title", plan["title"],
        "--body-file", str(out / "pr-body.md"), "--label", ",".join(plan["labels"]),
    ]).strip()
    print(f"opened {url}", file=sys.stderr)

    if plan["auto_merge"] and not check_is_required(base, run):
        leave_to_a_person(url, out / "pr-body.md", f"the check {REQUIRED_CHECK!r} is not required on {base}, so GitHub "
                          "would merge before the checks have run.", run)
    elif plan["auto_merge"]:
        try:
            run(["gh", "pr", "merge", url, "--auto", "--squash", "--delete-branch"])
        except subprocess.CalledProcessError:
            leave_to_a_person(url, out / "pr-body.md", "auto-merge could not be enabled. It may be off in the "
                              "repository settings.", run)
    if not has_pr_token:
        print("::warning::opened with the default token: checks do not start by themselves. Add the "
              "UPGRADE_PR_TOKEN secret, or close and reopen the pull request.", file=sys.stderr)

    for pr in json.loads(run(["gh", "pr", "list", "--label", "upgrade", "--state", "open",
                              "--json", "number,headRefName"])):
        if pr["headRefName"] != branch:
            run(["gh", "pr", "close", str(pr["number"]), "--delete-branch", "--comment", f"Superseded by {url}"])
    return url


# --- CLI -----------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--dest", default=str(ROOT / ".release"))
    for name in ("check", "open-pr"):
        sub.add_parser(name).add_argument("--out", default=str(ROOT / ".upgrade"))
    args = ap.parse_args(argv)
    has_pr_token = os.environ.get("HAS_PR_TOKEN") == "true"
    try:
        if args.cmd == "open-pr":
            open_pr(ROOT, Path(args.out), os.environ.get("BASE", "main"), has_pr_token, run_command)
            return 0
        fetch = http_fetcher(token())
        if args.cmd == "fetch":
            print(fetch_release(ROOT, Path(args.dest), fetch))
            return 0
        plan, body, version_text, files = check_upgrade(ROOT, fetch, has_pr_token)
        write_plan(Path(args.out), plan, body, version_text, files)
        print(json.dumps(plan))
        return 0
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
