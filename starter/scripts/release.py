#!/usr/bin/env python3
"""Fetch the pinned AWS DevOps Agent release, and propose upgrades.

    python3 scripts/release.py fetch [--dest .release]
        Download the release named in VERSION, check its sha256, unpack it into
        --dest and copy project.env next to it. Skips the download when --dest
        already holds that release.

    python3 scripts/release.py check [--out .upgrade]
        Look for a newer release. Prints the plan as JSON (empty object when up
        to date) and writes it to --out/plan.json, with --out/pr-body.md,
        --out/VERSION and the starter files that changed under --out/starter/:
          version, level (patch|minor|major), bootstrap_required, auto_merge,
          labels, branch, title, starter_files, edited_files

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
import urllib.request
from pathlib import Path
from typing import Callable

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


def starter_changes(root: Path, target: Files, pinned: Files | None) -> tuple[Files, list[str]]:
    """Starter files of the target release that differ from this repository,
    and which of those were edited here (they differ from the pinned
    release's starter, so the upgrade would undo the edit)."""
    changed = {}
    for path, (data, mode) in target.items():
        here = root / path
        if not here.is_file() or here.read_bytes() != data:
            changed[path] = (data, mode)
    if pinned is None:
        return changed, []

    def edited_here(path: str) -> bool:
        here = root / path
        return here.is_file() and (path not in pinned or here.read_bytes() != pinned[path][0])

    return changed, sorted(filter(edited_here, changed))


def check_upgrade(root: Path, fetch: Fetcher) -> tuple[dict, str, str, Files]:
    """Return (plan, pr body, new VERSION text, starter files to update);
    plan is {} when up to date."""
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

    target_starter = starter_archive(fetch, target)
    pinned_starter = starter_archive(fetch, current_release) if current_release else None
    changed, edited = starter_changes(root, target_starter, pinned_starter) if target_starter else ({}, [])
    auto_merge = lvl == "patch" and not bootstrap and not edited

    labels = ["upgrade", f"upgrade:{lvl}"]
    labels.append("needs-bootstrap" if bootstrap else ("auto-merge" if auto_merge else "needs-review"))
    plan = {
        "current": current,
        "version": new,
        "level": lvl,
        "bootstrap_required": bootstrap,
        "auto_merge": auto_merge,
        "labels": labels,
        "branch": f"upgrade/devops-agent-{new}",
        "title": f"Upgrade AWS DevOps Agent to {new} ({lvl})"
        + (" — run the bootstrap first" if bootstrap else ""),
        "starter_files": sorted(changed),
        "edited_files": edited,
    }
    return plan, pr_body(plan, repo, newer, reasons), pin(version_text, new, sha256), changed


def pr_body(plan: dict, repo: str, newer: list[dict], reasons: list[str]) -> str:
    cur, new = plan["current"], plan["version"]
    lines = [f"Upgrades the deployed release from **{cur}** to **{new}** ({plan['level']}).", ""]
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
        lines += ["Patch release without bootstrap changes: merges by itself once the checks pass.", ""]
    elif plan["edited_files"]:
        lines += ["This pull request replaces files that were edited in this repository: review it, then merge.", ""]
    else:
        lines += [f"{plan['level'].capitalize()} release: review the notes below, then merge to deploy.", ""]
    lines += [f"Merging deploys {new} through the deploy workflow. To go back, revert this pull request.", ""]
    if plan["starter_files"]:
        lines += ["## Starter files", "", f"These files of the {new} starter differ from this repository and are updated:", ""]
        lines += [
            f"- `{path}`" + (" (edited here: the edit is replaced, carry it over if you still need it)"
                             if path in plan["edited_files"] else "")
            for path in plan["starter_files"]
        ]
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

    starter = plan["starter_files"]
    # The default token may not change workflow files; GitHub rejects the push.
    left_out = [] if has_pr_token else [p for p in starter if p.startswith(WORKFLOWS)]
    body = (out / "pr-body.md").read_text()
    if left_out:
        body += "\n".join([
            "", "> [!WARNING]",
            "> Not included, because changing workflow files needs the `UPGRADE_PR_TOKEN` secret",
            "> (with *Workflows: read and write*). Copy them from the starter archive of this release:",
            *(f"> - `{p}`" for p in left_out), "",
        ])
        (out / "pr-body.md").write_text(body)

    run(["git", "switch", "-c", branch])
    shutil.copyfile(out / "VERSION", root / "VERSION")
    files = ["VERSION"]
    for path in starter:
        if path in left_out:
            continue
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(out / "starter" / path, root / path)
        files.append(path)
    run(["git", "add", "--", *files])
    run(["git", "-c", f"user.name={BOT[0]}", "-c", f"user.email={BOT[1]}", "commit", "-m", plan["title"]])
    run(["git", "push", "--force", "origin", branch])
    url = run([
        "gh", "pr", "create", "--base", base, "--head", branch, "--title", plan["title"],
        "--body-file", str(out / "pr-body.md"), "--label", ",".join(plan["labels"]),
    ]).strip()
    print(f"opened {url}", file=sys.stderr)

    if plan["auto_merge"]:
        try:
            run(["gh", "pr", "merge", url, "--auto", "--squash", "--delete-branch"])
        except subprocess.CalledProcessError:
            print("::warning::auto-merge could not be enabled (allow auto-merge in the repository settings, "
                  "or run make github-setup)", file=sys.stderr)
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
    try:
        if args.cmd == "open-pr":
            base = os.environ.get("BASE", "main")
            open_pr(ROOT, Path(args.out), base, os.environ.get("HAS_PR_TOKEN") == "true", run_command)
            return 0
        fetch = http_fetcher(token())
        if args.cmd == "fetch":
            print(fetch_release(ROOT, Path(args.dest), fetch))
            return 0
        plan, body, version_text, files = check_upgrade(ROOT, fetch)
        write_plan(Path(args.out), plan, body, version_text, files)
        print(json.dumps(plan))
        return 0
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
