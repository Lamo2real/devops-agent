#!/usr/bin/env python3
"""Package a product release: one versioned bundle plus its checksum.

    python3 scripts/package_release.py check-version v1.2.3
    python3 scripts/package_release.py build --version v1.2.3 --out dist
    python3 scripts/package_release.py add-apps --from apps --out dist

`build` expects the Lambda package in build/lambda (scripts/build_lambda.sh)
and writes to --out:

    devops-agent-v1.2.3.tar.gz          Terraform, scripts, skills, lambda.zip,
                                        release.json (the bundle customers run)
    devops-agent-v1.2.3.tar.gz.sha256   its checksum (sha256sum format)
    devops-agent-starter-v1.2.3.tar.gz  the customer starter, VERSION pinned to
                                        this release (see starter/README.md)
    release.json                        version and bootstrap digest, for the
                                        upgrade workflow in customer repos
    NOTES.md                            the top of the release notes

`add-apps` checks the installers of the Crew Room (desktop/build.sh) and copies
them to --out. It takes those eight files and refuses anything else.

The bootstrap digest fingerprints the bootstrap stack. When it differs between
two releases, the AWS administrator must run `make bootstrap` again before
the upgrade is deployed (docs/ONBOARDING.md); customers' upgrade pull requests
are told so and never auto-merge.

Only the Python standard library is used. Archives are reproducible: sorted
entries, fixed timestamps and owners.
"""

from __future__ import annotations

import argparse
import functools
import gzip
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_RE = re.compile(r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
FIXED_MTIME = 946684800  # 2000-01-01, inside the zip format's range

# Files of the repository that go into the bundle (git-tracked only).
BUNDLE_PREFIXES = ("terraform/", "scripts/", "knowledge/")
BUNDLE_FILES = (
    "Makefile",
    "LICENSE",
    "THIRD_PARTY_NOTICES",
    "README.md",
    "project.env.example",
    "requirements-dev.txt",
    "src/requirements.txt",
    "docs/ONBOARDING.md",
    "docs/START-HERE.md",
)
# The bootstrap stack: what the AWS administrator applies with `make bootstrap`,
# and the code that renders its inputs (config.py, run on BOOTSTRAP_VARIANTS).
BOOTSTRAP_PREFIXES = ("terraform/bootstrap/",)
BOOTSTRAP_FILES = ("scripts/bootstrap.sh", "scripts/lib.sh")
BOOTSTRAP_INPUT_SOURCES = ("scripts/config.py", "project.env.example")
STARTER_DIR = "starter/"
APPS = ("Crew-Room.dmg", "Crew-Room-Setup.exe", "Crew-Room.AppImage", "Crew-Room.deb")


class ReleaseError(Exception):
    pass


def check_version(version: str) -> str:
    if not VERSION_RE.match(version):
        raise ReleaseError(f"{version!r} is not a release version like v1.2.3")
    return version


def bundle_paths(tracked: list[str]) -> list[str]:
    """Tracked files that belong in the bundle, sorted."""
    keep = []
    for path in tracked:
        if "/tests/" in path or path.endswith(".tftest.hcl"):
            continue  # Terraform mock tests stay in the product repository
        if path in BUNDLE_FILES or path.startswith(BUNDLE_PREFIXES):
            keep.append(path)
    return sorted(set(keep))


def is_bootstrap_file(path: str) -> bool:
    return path in BOOTSTRAP_FILES or (path.startswith(BOOTSTRAP_PREFIXES) and "/tests/" not in path)


# Settings render_bootstrap_tfvars branches on, each rendered on top of the
# example: every GITHUB_MODE, and an existing OIDC provider with a set subject prefix.
BOOTSTRAP_VARIANTS = (
    {"GITHUB_MODE": "off"},
    {"GITHUB_MODE": "app"},
    {"GITHUB_MODE": "token"},
    {"CREATE_GITHUB_OIDC_PROVIDER": "false", "DEPLOY_GITHUB_OIDC_SUB_PREFIX": "repo:acme-ab@1/devops-agent@2"},
)


def with_settings(env: str, settings: dict[str, str]) -> str:
    for key, value in settings.items():
        env, found = re.subn(rf"(?m)^{key}=.*$", f"{key}={value}", env)
        if not found:
            raise ReleaseError(f"project.env.example has no {key}= line")
    return env


@functools.cache
def bootstrap_inputs(config_py: bytes, example_env: bytes) -> bytes:
    """What `config.py bootstrap` renders from the example settings in each
    of BOOTSTRAP_VARIANTS. A change elsewhere in config.py leaves it as it is."""
    example = example_env.decode()
    rendered = []
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config.py"
        config.write_bytes(config_py)
        env = Path(tmp) / "project.env"
        for settings in BOOTSTRAP_VARIANTS:
            env.write_text(with_settings(example, settings))
            run = subprocess.run(
                [sys.executable, str(config), "--env-file", str(env), "bootstrap"], capture_output=True
            )
            if run.returncode:
                raise ReleaseError(
                    f"config.py bootstrap failed on project.env.example with {settings}:\n{run.stderr.decode()}"
                )
            rendered.append(run.stdout)
    return b"".join(rendered)


def bootstrap_digest(files: dict[str, bytes]) -> str:
    """sha256 over the bootstrap stack's files (path and content) and its rendered inputs."""
    h = hashlib.sha256()
    for path in sorted(files):
        if is_bootstrap_file(path):
            h.update(path.encode() + b"\0" + hashlib.sha256(files[path]).digest())
    inputs = bootstrap_inputs(files["scripts/config.py"], files["project.env.example"])
    h.update(b"inputs\0" + hashlib.sha256(inputs).digest())
    return h.hexdigest()


# In the Lambda package: the version Help names (crew/guides.py).
VERSION_FILE = "devops_agent_lambdas/crew/guide/VERSION"


def zip_dir(src: Path, version: str) -> bytes:
    """Reproducible zip of a directory (the Lambda package), with the version in it."""
    buf = io.BytesIO()
    files = {p.relative_to(src).as_posix(): p for p in src.rglob("*") if p.is_file()}
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted({*files, VERSION_FILE}):
            path = files.get(name) if name != VERSION_FILE else None
            info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
            info.external_attr = (0o755 if path and path.stat().st_mode & 0o111 else 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, path.read_bytes() if path else f"{version}\n".encode())
    return buf.getvalue()


def tar_gz(files: dict[str, bytes], prefix: str, executable: set[str]) -> bytes:
    """Reproducible .tar.gz with every file under prefix/."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(files):
            data = files[path]
            info = tarfile.TarInfo(f"{prefix}/{path}")
            info.size = len(data)
            info.mtime = FIXED_MTIME
            info.mode = 0o755 if path in executable else 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as gz:
        gz.write(raw.getvalue())
    return out.getvalue()


def sha256_line(data: bytes, name: str) -> str:
    return f"{hashlib.sha256(data).hexdigest()}  {name}\n"


def build(
    version: str,
    root: Path,
    tracked: list[str],
    lambda_dir: Path,
    out: Path,
    bootstrap_changed: bool = False,
    help_models_changed: Sequence[str] = (),
) -> dict:
    """Write the release files to out and return the manifest."""
    check_version(version)
    if not (lambda_dir / "devops_agent_lambdas").is_dir():
        raise ReleaseError(f"no Lambda package in {lambda_dir} (run scripts/build_lambda.sh)")

    paths = bundle_paths(tracked)
    files = {p: (root / p).read_bytes() for p in paths}
    executable = {p for p in paths if (root / p).stat().st_mode & 0o111}
    digest = bootstrap_digest(files)
    manifest = {
        "version": version,
        "bootstrap_digest": digest,
        # Relative to the release before this one; customers that skip releases
        # compare digests (starter/scripts/release.py).
        "bootstrap_changed": bootstrap_changed,
        # Then the AWS administrator turns the new model on, and the upgrade waits for it.
        "help_model_changed": bool(help_models_changed),
    }
    files["lambda.zip"] = zip_dir(lambda_dir, version)
    files["release.json"] = (json.dumps(manifest, indent=2) + "\n").encode()

    out.mkdir(parents=True, exist_ok=True)
    name = f"devops-agent-{version}"
    bundle = tar_gz(files, name, executable)
    (out / f"{name}.tar.gz").write_bytes(bundle)
    (out / f"{name}.tar.gz.sha256").write_text(sha256_line(bundle, f"{name}.tar.gz"))
    (out / "release.json").write_bytes(files["release.json"])

    starter = {}
    starter_exec = set()
    for p in sorted(t for t in tracked if t.startswith(STARTER_DIR)):
        rel = p[len(STARTER_DIR):]
        data = (root / p).read_bytes()
        if rel == "VERSION":
            data = pin_version_file(data.decode(), version, hashlib.sha256(bundle).hexdigest()).encode()
        starter[rel] = data
        if (root / p).stat().st_mode & 0o111:
            starter_exec.add(rel)
    if starter:
        (out / f"devops-agent-starter-{version}.tar.gz").write_bytes(
            tar_gz(starter, f"devops-agent-starter-{version}", starter_exec)
        )

    notes = [f"## {version}", ""]
    if bootstrap_changed:
        notes += [
            "**Needs the bootstrap re-run.** This release changes the bootstrap stack. The AWS",
            "administrator runs `make bootstrap` (docs/START-HERE.md, Part 13) before the upgrade is",
            "merged. Upgrade pull requests for this release never auto-merge.",
            "",
        ]
    if help_models_changed:
        default = default_help_model(files["project.env.example"])
        choices = " or ".join(f"`ASSISTANT_MODEL={c}`" + (" (the default)" if c == default else "") for c in help_models_changed)
        notes += [
            f"**Help uses another Claude model from this release on.** With `ASSISTANT_ENABLED=true` and {choices},",
            "the AWS administrator runs `make bootstrap ONLY=help-models` on the upgrade's branch before it is",
            "merged. Until then Help cannot answer; everything else works.",
            "",
        ]
    notes += [
        "**Was your repository made from v1.0.0?** Upgrades then change only `VERSION`, not the",
        "workflows. Copy the newer files over once: docs/START-HERE.md, Part 13, \"Repositories",
        "made from v1.0.0\". No `project.env` in the folder? Run",
        "`gh variable get PROJECT_ENV > project.env` before `make bootstrap`.",
        "",
        f"Customers pin `version={version}` in `VERSION`; the deploy workflow downloads",
        f"`{name}.tar.gz` and checks it against `sha256` in `VERSION` and the `.sha256` asset.",
        "",
    ]
    (out / "NOTES.md").write_text("\n".join(notes))
    return manifest


def add_apps(source: Path, out: Path) -> None:
    """Copy the installers and their checksums to out. They come from jobs that run much code of
    others, so a file that is not expected there stops the release."""
    expected = {name for app in APPS for name in (app, f"{app}.sha256")}
    found = {p.relative_to(source).as_posix() for p in source.rglob("*")}
    if found != expected:
        raise ReleaseError(f"the apps are not the eight expected files: {sorted(found ^ expected)}")
    files = {}
    for name in expected:
        if (source / name).is_symlink() or not (source / name).is_file():
            raise ReleaseError(f"{name} is not a file")
        files[name] = (source / name).read_bytes()
    for app in APPS:
        if files[f"{app}.sha256"] != sha256_line(files[app], app).encode():
            raise ReleaseError(f"{app} does not match its checksum")
    for name, data in files.items():
        with (out / name).open("xb") as new:
            new.write(data)


def pin_version_file(text: str, version: str, sha256: str) -> str:
    """The starter's VERSION with version= and sha256= set (same code as its upgrades)."""
    sys.path.insert(0, str(ROOT / "starter" / "scripts"))
    try:
        import release  # starter/scripts/release.py
    finally:
        sys.path.pop(0)
    return release.pin(text, version, sha256)


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True, text=True).stdout


def last_release(version: str) -> str:
    """The newest release tag before version, or nothing."""
    tags = [t for t in git("tag", "--list", "v*").split() if VERSION_RE.match(t)]
    return max((t for t in tags if parse(t) < parse(version)), key=parse, default="")


def changed_since_last(version: str) -> bool:
    """Does the bootstrap differ from the newest release tag before version? Both sides as committed:
    `terraform init` in `make test` adds this computer's provider hash to the lock file in the folder."""
    older = last_release(version)
    return bool(older) and digest_at(older) != digest_at("HEAD")


def help_models(config_py: bytes, example_env: bytes) -> dict[str, str]:
    """The Claude models Help uses for each value of ASSISTANT_MODEL. Empty: that release has no Help."""
    if b"ASSISTANT_ENABLED" not in config_py:
        return {}
    with tempfile.TemporaryDirectory() as tmp:
        config, env = Path(tmp) / "config.py", Path(tmp) / "project.env"
        config.write_bytes(config_py)

        def run(*command: str) -> str:
            done = subprocess.run([sys.executable, *command], cwd=tmp, capture_output=True, text=True)
            if done.returncode:
                raise ReleaseError(f"config.py cannot name the models of Help:\n{done.stderr}")
            return done.stdout.strip()

        found = {}
        for choice in run("-c", "import config; print(*config.ASSISTANT_MODELS)").split():
            env.write_text(with_settings(example_env.decode(), {
                "ASSISTANT_ENABLED": "true", "ASSISTANT_MODEL": choice, "ASSISTANT_DAILY_USD": "5",  # enough for each of them
                "CREW_ENABLED": "true", "CREW_ADMIN_EMAILS": "ops@example.com"}))
            found[choice] = run(str(config), "--env-file", str(env), "get", "ASSISTANT_MODELS")
        return found


def default_help_model(example_env: bytes) -> str:
    found = re.search(rb"(?m)^ASSISTANT_MODEL=(\w+)", example_env)
    return found[1].decode() if found else ""


def changed_help_models(older: tuple[bytes, bytes], newer: tuple[bytes, bytes]) -> list[str]:
    """The values of ASSISTANT_MODEL that stand for other models than before, and a new default. AWS turns
    each model on separately. Each release: its config.py and its project.env.example."""
    before, now = help_models(*older), help_models(*newer)
    default = default_help_model(newer[1])
    return [c for c in now if before and (before.get(c, now[c]) != now[c] or c == default != default_help_model(older[1]))]


def help_models_changed_since_last(version: str) -> list[str]:
    older = last_release(version)
    if not older:
        return []
    before, now = (tuple(git("show", f"{ref}:{path}").encode() for path in BOOTSTRAP_INPUT_SOURCES) for ref in (older, "HEAD"))
    return changed_help_models(before, now)


def digest_at(ref: str) -> str:
    tracked = git("ls-tree", "-r", "--name-only", ref).split("\n")
    files = {}
    for p in tracked:
        if is_bootstrap_file(p) or p in BOOTSTRAP_INPUT_SOURCES:
            files[p] = subprocess.run(
                ["git", "-C", str(ROOT), "show", f"{ref}:{p}"], check=True, capture_output=True
            ).stdout
    return bootstrap_digest(files)


def parse(version: str) -> tuple[int, int, int]:
    m = VERSION_RE.match(version)
    if not m:
        raise ReleaseError(f"{version!r} is not a release version like v1.2.3")
    return tuple(int(x) for x in m.groups())  # type: ignore[return-value]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    cv = sub.add_parser("check-version")
    cv.add_argument("version")
    b = sub.add_parser("build")
    b.add_argument("--version", required=True)
    b.add_argument("--out", default="dist")
    b.add_argument("--lambda-dir", default=str(ROOT / "build" / "lambda"))
    a = sub.add_parser("add-apps")
    a.add_argument("--from", dest="source", required=True)
    a.add_argument("--out", default="dist")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "check-version":
            check_version(args.version)
            print(args.version)
            return 0
        if args.cmd == "add-apps":
            add_apps(Path(args.source), Path(args.out))
            return 0
        tracked = [p for p in git("ls-files").split("\n") if p]
        manifest = build(
            args.version,
            ROOT,
            tracked,
            Path(args.lambda_dir),
            Path(args.out),
            bootstrap_changed=changed_since_last(args.version),
            help_models_changed=help_models_changed_since_last(args.version),
        )
        print(json.dumps(manifest))
        return 0
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
