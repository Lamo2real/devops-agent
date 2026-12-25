"""Release packaging (scripts/package_release.py) and the customer starter's
fetch and upgrade logic (starter/scripts/release.py). No network: releases
are served from memory."""

import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

import config
import package_release as pkg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "starter" / "scripts"))
import release as rel  # noqa: E402

REPO = "vendor/devops-agent"


# --- helpers -------------------------------------------------------------------


STARTER = {
    "Makefile": "fetch:\n",
    "scripts/release.py": "#!/usr/bin/env python3\n",
    ".github/workflows/upgrade.yml": "name: upgrade\n",
}


def make_source(
    tmp_path: Path, bootstrap_tf: str = "# bootstrap v1\n", starter: dict[str, str | None] | None = None
) -> tuple[Path, list[str], Path]:
    """A minimal product checkout (with the real config.py, which renders the
    bootstrap inputs) and a built Lambda package. `starter` changes starter
    files; None removes one."""
    starter_files = {path: text for path, text in {**STARTER, **(starter or {})}.items() if text is not None}
    src = tmp_path / "src-root"
    files = {
        "Makefile": "all:\n",
        "LICENSE": "license\n",
        "THIRD_PARTY_NOTICES": "notices\n",
        "README.md": "readme\n",
        "project.env.example": (ROOT / "project.env.example").read_text(),
        "scripts/config.py": (ROOT / "scripts" / "config.py").read_text(),
        "requirements-dev.txt": "-r src/requirements.txt\n",
        "src/requirements.txt": "boto3\n",
        "src/devops_agent_lambdas/app.py": "code\n",
        "docs/ONBOARDING.md": "onboarding\n",
        "docs/START-HERE.md": "start here\n",
        "docs/design/x.html": "design\n",
        "scripts/bootstrap.sh": "#!/bin/bash\n",
        "scripts/deploy.sh": "#!/bin/bash\n",
        "terraform/bootstrap/main.tf": bootstrap_tf,
        "terraform/bootstrap/tests/bootstrap.tftest.hcl": "test\n",
        "terraform/main/main.tf": "# main\n",
        "terraform/main/tests/main.tftest.hcl": "test\n",
        "knowledge/skills/disk-space/SKILL.md": "skill\n",
        "tests/test_x.py": "test\n",
        "starter/VERSION": f"# pinned\nrepository={REPO}\nversion=v1.0.0\nsha256=\n",
        **{f"starter/{path}": text for path, text in starter_files.items()},
    }
    for path, text in files.items():
        p = src / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    for exe in ("scripts/bootstrap.sh", "scripts/deploy.sh", "starter/scripts/release.py"):
        (src / exe).chmod(0o755)
    lam = tmp_path / "lambda"
    (lam / "devops_agent_lambdas").mkdir(parents=True)
    (lam / "devops_agent_lambdas" / "app.py").write_text("code\n")
    (lam / "boto3").mkdir()
    (lam / "boto3" / "__init__.py").write_text("")
    return src, sorted(files), lam


class FakeGitHub:
    """Serves releases like the GitHub REST API."""

    def __init__(self):
        self.releases: list[dict] = []
        self.assets: dict[str, bytes] = {}
        self.calls: list[str] = []

    def add(self, tag, files: dict[str, bytes], body="notes", draft=False, prerelease=False):
        assets = []
        for name, data in files.items():
            url = f"https://api.github.com/repos/{REPO}/releases/assets/{tag}/{name}"
            self.assets[url] = data
            assets.append({"name": name, "url": url})
        self.releases.append(
            {"tag_name": tag, "body": body, "draft": draft, "prerelease": prerelease, "assets": assets}
        )

    def add_built(self, tmp_path: Path, tag: str, bootstrap_tf="# bootstrap v1\n", body=None, changed=False,
                  starter=None, with_starter=True, help_models=()):
        src, tracked, lam = make_source(tmp_path / tag, bootstrap_tf, starter)
        out = tmp_path / tag / "dist"
        pkg.build(tag, src, tracked, lam, out, bootstrap_changed=changed, help_models_changed=help_models)
        name = f"devops-agent-{tag}.tar.gz"
        assets = {
            name: (out / name).read_bytes(),
            name + ".sha256": (out / (name + ".sha256")).read_bytes(),
            "release.json": (out / "release.json").read_bytes(),
        }
        if with_starter:
            starter = f"devops-agent-starter-{tag}.tar.gz"
            assets[starter] = (out / starter).read_bytes()
        self.add(tag, assets, body=body or f"notes for {tag}")
        return out

    def __call__(self, url: str, accept: str) -> bytes:
        self.calls.append(url)
        if url in self.assets:
            assert accept == "application/octet-stream"
            return self.assets[url]
        prefix = f"https://api.github.com/repos/{REPO}/releases"
        if url.startswith(prefix + "/tags/"):
            tag = url.rsplit("/", 1)[1]
            for r in self.releases:
                if r["tag_name"] == tag:
                    return json.dumps(r).encode()
            raise rel.ReleaseError(f"GET {url}: HTTP 404")
        if url.startswith(prefix + "?"):
            page = int(url.rsplit("page=", 1)[1])
            return json.dumps(self.releases if page == 1 else []).encode()
        raise AssertionError(f"unexpected URL {url}")


def customer_repo(tmp_path: Path, version="v1.0.0", sha256="") -> Path:
    """A customer repository created from the starter of `version` (as make_source builds it)."""
    root = tmp_path / "customer"
    root.mkdir(parents=True, exist_ok=True)
    (root / "VERSION").write_text(
        f"# The release this repository deploys.\nrepository={REPO}\nversion={version}\nsha256={sha256}\n"
    )
    for path, text in STARTER.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    return root


# --- package_release.py ----------------------------------------------------------


def test_check_version():
    assert pkg.check_version("v1.2.3") == "v1.2.3"
    for bad in ("1.2.3", "v1.2", "v1.02.3", "v1.2.3-rc1"):
        with pytest.raises(pkg.ReleaseError):
            pkg.check_version(bad)


def test_bundle_has_terraform_scripts_skills_but_no_tests_or_source(tmp_path):
    _, tracked, _ = make_source(tmp_path)
    paths = pkg.bundle_paths(tracked)
    assert "terraform/bootstrap/main.tf" in paths
    assert "scripts/deploy.sh" in paths
    assert "knowledge/skills/disk-space/SKILL.md" in paths
    assert "src/requirements.txt" in paths and "THIRD_PARTY_NOTICES" in paths and "docs/ONBOARDING.md" in paths and "docs/START-HERE.md" in paths
    for absent in (
        "terraform/main/tests/main.tftest.hcl",
        "tests/test_x.py",
        "src/devops_agent_lambdas/app.py",
        "docs/design/x.html",
        "starter/VERSION",
    ):
        assert absent not in paths


def test_bootstrap_digest_changes_only_with_the_bootstrap_stack():
    config = (ROOT / "scripts" / "config.py").read_bytes()
    base = {
        "terraform/bootstrap/main.tf": b"a", "scripts/bootstrap.sh": b"b", "scripts/lib.sh": b"l",
        "terraform/main/main.tf": b"c", "scripts/config.py": config,
        "project.env.example": (ROOT / "project.env.example").read_bytes(),
    }
    d = pkg.bootstrap_digest(base)
    assert pkg.bootstrap_digest({**base, "terraform/main/main.tf": b"changed"}) == d
    assert pkg.bootstrap_digest({**base, "terraform/bootstrap/tests/x.tftest.hcl": b"t"}) == d
    assert pkg.bootstrap_digest({**base, "scripts/config.py": config + b"\n# unrelated change\n"}) == d
    assert pkg.bootstrap_digest({**base, "terraform/bootstrap/main.tf": b"changed"}) != d
    assert pkg.bootstrap_digest({**base, "scripts/bootstrap.sh": b"changed"}) != d
    assert pkg.bootstrap_digest({**base, "scripts/lib.sh": b"changed"}) != d


def test_bootstrap_digest_follows_what_config_py_renders_for_the_bootstrap():
    config = (ROOT / "scripts" / "config.py").read_text()
    base = {"scripts/config.py": config.encode(), "project.env.example": (ROOT / "project.env.example").read_bytes()}
    d = pkg.bootstrap_digest(base)
    renamed_tag = config.replace('"ManagedBy": "terraform"', '"ManagedBy": "tf"')
    token_mode = config.replace('"github_token_mode": cfg["GITHUB_MODE"] == "token"',
                                '"github_token_mode": cfg["GITHUB_MODE"] in ("token", "app")')
    always_create = config.replace('"create_github_oidc_provider": cfg["CREATE_GITHUB_OIDC_PROVIDER"]',
                                   '"create_github_oidc_provider": True')
    sub_prefix = config.replace('"github_oidc_sub_prefix": cfg["DEPLOY_GITHUB_OIDC_SUB_PREFIX"]',
                                '"github_oidc_sub_prefix": cfg["DEPLOY_GITHUB_OIDC_SUB_PREFIX"].split("@")[0]')
    variants = (renamed_tag, token_mode, always_create, sub_prefix)
    assert config not in variants
    for changed in variants:
        assert pkg.bootstrap_digest({**base, "scripts/config.py": changed.encode()}) != d


def test_bootstrap_digest_refuses_an_example_config_py_cannot_render():
    with pytest.raises(pkg.ReleaseError, match="project.env.example"):
        pkg.bootstrap_digest({"scripts/config.py": (ROOT / "scripts" / "config.py").read_bytes(),
                              "project.env.example": b"PROJECT_NAME=x\n"})


def test_build_is_reproducible_and_complete(tmp_path):
    src, tracked, lam = make_source(tmp_path)
    m1 = pkg.build("v1.2.3", src, tracked, lam, tmp_path / "a")
    m2 = pkg.build("v1.2.3", src, tracked, lam, tmp_path / "b")
    name = "devops-agent-v1.2.3.tar.gz"
    data = (tmp_path / "a" / name).read_bytes()
    assert data == (tmp_path / "b" / name).read_bytes()
    assert m1 == m2 and m1["version"] == "v1.2.3" and m1["bootstrap_changed"] is False

    line = (tmp_path / "a" / (name + ".sha256")).read_text()
    assert line == f"{hashlib.sha256(data).hexdigest()}  {name}\n"

    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = tar.getnames()
        assert all(n.startswith("devops-agent-v1.2.3/") for n in names)
        assert tar.getmember("devops-agent-v1.2.3/scripts/deploy.sh").mode == 0o755
        assert tar.getmember("devops-agent-v1.2.3/Makefile").mode == 0o644
        manifest = json.loads(tar.extractfile("devops-agent-v1.2.3/release.json").read())
        assert manifest == m1
        lambda_zip = tar.extractfile("devops-agent-v1.2.3/lambda.zip").read()
    import zipfile

    assert sorted(zipfile.ZipFile(io.BytesIO(lambda_zip)).namelist()) == [
        "boto3/__init__.py",
        "devops_agent_lambdas/app.py",
        "devops_agent_lambdas/crew/guide/VERSION",  # what Help says it is
    ]
    assert zipfile.ZipFile(io.BytesIO(lambda_zip)).read("devops_agent_lambdas/crew/guide/VERSION") == b"v1.2.3\n"

    starter = tmp_path / "a" / "devops-agent-starter-v1.2.3.tar.gz"
    with tarfile.open(starter) as tar:
        version = tar.extractfile("devops-agent-starter-v1.2.3/VERSION").read().decode()
        assert tar.getmember("devops-agent-starter-v1.2.3/scripts/release.py").mode == 0o755
    assert "# pinned" in version
    assert "version=v1.2.3" in version
    assert f"sha256={hashlib.sha256(data).hexdigest()}" in version


def test_build_flags_a_bootstrap_change_in_the_notes(tmp_path):
    src, tracked, lam = make_source(tmp_path)
    same = pkg.build("v1.0.1", src, tracked, lam, tmp_path / "same")
    assert "bootstrap re-run" not in (tmp_path / "same" / "NOTES.md").read_text()
    assert "gh variable get PROJECT_ENV > project.env" in (tmp_path / "same" / "NOTES.md").read_text()
    changed = pkg.build("v1.1.0", src, tracked, lam, tmp_path / "changed", bootstrap_changed=True)
    assert changed["bootstrap_changed"] is True
    assert "Needs the bootstrap re-run" in (tmp_path / "changed" / "NOTES.md").read_text()
    assert same["bootstrap_digest"] == changed["bootstrap_digest"]


def test_build_names_the_choices_of_help_that_changed(tmp_path):
    src, tracked, lam = make_source(tmp_path)
    same = pkg.build("v1.0.1", src, tracked, lam, tmp_path / "same")
    assert same["help_model_changed"] is False and "help-models" not in (tmp_path / "same" / "NOTES.md").read_text()
    changed = pkg.build("v1.0.2", src, tracked, lam, tmp_path / "opus", help_models_changed=["opus"])
    notes = (tmp_path / "opus" / "NOTES.md").read_text()
    assert changed["help_model_changed"] is True and "make bootstrap ONLY=help-models" in notes
    assert "`ASSISTANT_MODEL=opus`" in notes and "sonnet" not in notes
    pkg.build("v1.0.3", src, tracked, lam, tmp_path / "two", help_models_changed=["sonnet", "opus"])
    assert "`ASSISTANT_MODEL=sonnet` (the default) or `ASSISTANT_MODEL=opus`" in (tmp_path / "two" / "NOTES.md").read_text()


def test_only_a_committed_change_of_the_bootstrap_counts(tmp_path, monkeypatch):
    """The release runs `make test` first, and its `terraform init` writes to the lock file in the folder."""
    monkeypatch.setattr(pkg, "ROOT", tmp_path)

    def commit(path, text, tag=""):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
        pkg.git("add", "-A")
        pkg.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x")
        if tag:
            pkg.git("tag", tag)
    pkg.git("init", "-q")
    for path in pkg.BOOTSTRAP_INPUT_SOURCES:
        commit(path, (ROOT / path).read_text())
    lock = "terraform/bootstrap/.terraform.lock.hcl"
    commit(lock, "hashes = [mac]\n")
    assert pkg.changed_since_last("v1.0.0") is False  # the first release
    commit("terraform/bootstrap/main.tf", "# one\n", tag="v1.0.0")
    commit("src/app.py", "pass\n", tag="v1.0.1")
    (tmp_path / lock).write_text("hashes = [mac, linux]\n")
    assert pkg.changed_since_last("v1.0.1") is False
    commit("terraform/bootstrap/main.tf", "# two\n")
    assert pkg.changed_since_last("v1.0.2") is True


def test_build_needs_the_lambda_package(tmp_path):
    src, tracked, _ = make_source(tmp_path)
    with pytest.raises(pkg.ReleaseError, match="build_lambda"):
        pkg.build("v1.0.0", src, tracked, tmp_path / "nothing", tmp_path / "out")


def test_real_repository_bundle_paths():
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True).stdout.split()
    if not tracked:
        pytest.skip("not a git checkout")
    paths = pkg.bundle_paths(tracked)
    for needed in ("Makefile", "scripts/deploy.sh", "scripts/config.py", "terraform/main/versions.tf",
                   "terraform/bootstrap/main.tf", "knowledge/AGENTS.md", "src/requirements.txt"):
        assert needed in paths
    assert not [p for p in paths if p.startswith("desktop/")]


APPS = ("Crew-Room.dmg", "Crew-Room-Setup.exe", "Crew-Room.AppImage", "Crew-Room.deb")


def release_jobs() -> str:
    return (ROOT / ".github/workflows/release.yml").read_text().split("\njobs:\n")[1]


def test_a_release_has_all_apps_or_is_not_published():
    jobs = release_jobs()
    assert pkg.APPS == APPS
    assert "uses: ./.github/workflows/desktop.yml" in jobs
    assert "\n    needs: desktop" in jobs[jobs.index("  release:\n"):]
    create = jobs[jobs.index("gh release create"):jobs.index("--verify-tag")]
    for app in APPS:
        assert f"dist/{app} dist/{app}.sha256" in create
        assert f"out/{app}" in (ROOT / "desktop/build.sh").read_text()


def test_the_apps_are_never_unpacked_next_to_the_bundle():
    jobs = release_jobs()
    assert re.findall(r"^ +path: (.*)$", jobs[:jobs.index("add-apps")], re.M) == ["${{ runner.temp }}/apps"]
    assert "download-artifact" not in jobs[jobs.index("add-apps"):]


def test_a_tag_is_checked_before_anything_is_built_or_signed():
    check, rest = release_jobs().split("\n  desktop:\n")
    assert "check-version" in check and "git merge-base --is-ancestor" in check and "secrets." not in check
    assert "\n    needs: check" in rest[:rest.index("\n  release:\n")]


def test_only_a_release_tag_gets_the_signing_secrets():
    lines = [line for line in (ROOT / ".github/workflows/desktop.yml").read_text().splitlines() if "secrets." in line]
    assert len(lines) == 12
    for line in lines:
        assert re.search(r"\$\{\{ github\.event_name == 'push' && secrets\.\w+ \|\| '' \}\}$", line), line


def app_files(folder: Path) -> Path:
    folder.mkdir()
    for app in APPS:
        (folder / app).write_bytes(app.encode())
        (folder / f"{app}.sha256").write_text(pkg.sha256_line(app.encode(), app))
    return folder


def test_add_apps_copies_the_eight_files(tmp_path):
    out = tmp_path / "dist"
    out.mkdir()
    (out / "release.json").write_text("ours")
    assert pkg.main(["add-apps", "--from", str(app_files(tmp_path / "apps")), "--out", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == sorted(["release.json", *APPS, *(f"{a}.sha256" for a in APPS)])
    assert (out / "Crew-Room.dmg").read_bytes() == b"Crew-Room.dmg"
    assert (out / "release.json").read_text() == "ours"


@pytest.mark.parametrize("spoil", [
    lambda apps: (apps / "devops-agent-v1.2.3.tar.gz").write_text("not ours"),
    lambda apps: (apps / "release.json").write_text("{}"),
    lambda apps: (apps / "more").mkdir(),
    lambda apps: (apps / "Crew-Room.deb").unlink(),
    lambda apps: (apps / "Crew-Room.deb").write_text("changed"),
    lambda apps: (apps / "Crew-Room.deb.sha256").write_text(pkg.sha256_line(b"Crew-Room.deb", "../release.json")),
    lambda apps: ((apps / "Crew-Room.deb").unlink(), (apps / "Crew-Room.deb").symlink_to("Crew-Room.dmg")),
])
def test_add_apps_refuses_anything_else(tmp_path, capsys, spoil):
    apps, out = app_files(tmp_path / "apps"), tmp_path / "dist"
    out.mkdir()
    spoil(apps)
    assert pkg.main(["add-apps", "--from", str(apps), "--out", str(out)]) == 1
    assert "error:" in capsys.readouterr().err
    assert not list(out.iterdir())


def test_the_linux_build_uses_only_tools_with_a_known_checksum():
    sums = (ROOT / "desktop/linux-tools.sha256").read_text().splitlines()
    assert len(sums) == 4 and all(re.fullmatch(r"[0-9a-f]{64}  \S+", line) for line in sums)
    script = (ROOT / "desktop/linux-tools.sh").read_text()
    assert "sha256sum -c" in script and "/continuous/" not in script
    build = (ROOT / "desktop/build.sh").read_text()
    assert build.index("linux-tools.sh") < build.index("--bundles appimage")


def test_the_apps_alone_do_not_deploy_to_aws():
    ignored = re.search(r"paths-ignore: (\[.*\])", (ROOT / ".github/workflows/deploy.yml").read_text())
    assert "desktop/**" in json.loads(ignored[1])


# --- starter: VERSION --------------------------------------------------------------


def test_version_file(tmp_path):
    root = customer_repo(tmp_path)
    v = rel.read_version_file(root / "VERSION")
    assert v == {"repository": REPO, "version": "v1.0.0", "sha256": ""}
    (root / "VERSION").write_text("repository=x\nversion=v1.0.0\n")
    with pytest.raises(rel.ReleaseError, match="owner/name"):
        rel.read_version_file(root / "VERSION")
    (root / "VERSION").write_text(f"repository={REPO}\nversion=1.0\n")
    with pytest.raises(rel.ReleaseError, match="v1.2.3"):
        rel.read_version_file(root / "VERSION")
    (root / "VERSION").write_text(f"repository={REPO}\nversion=v1.0.0\nsha256=abc\n")
    with pytest.raises(rel.ReleaseError, match="sha256"):
        rel.read_version_file(root / "VERSION")


def test_pin_keeps_comments_and_other_keys():
    text = "# keep me\n# version=v0 in a comment\nrepository=a/b\nversion=v1.0.0\nsha256=\n"
    out = rel.pin(text, "v1.0.1", "f" * 64)
    assert out == f"# keep me\n# version=v0 in a comment\nrepository=a/b\nversion=v1.0.1\nsha256={'f' * 64}\n"
    assert rel.pin("repository=a/b\n", "v2.0.0", "e" * 64).endswith(f"version=v2.0.0\nsha256={'e' * 64}\n")


def test_level():
    assert rel.level("v1.2.3", "v1.2.9") == "patch"
    assert rel.level("v1.2.3", "v1.3.0") == "minor"
    assert rel.level("v1.2.3", "v2.0.0") == "major"


# --- starter: fetch ----------------------------------------------------------------


def test_fetch_unpacks_verifies_and_copies_project_env(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    root = customer_repo(tmp_path)
    (root / "project.env").write_text("PROJECT_NAME=customer\n")
    dest = root / ".release"
    assert rel.fetch_release(root, dest, gh) == "v1.0.0"
    assert config.product_repository(dest) == REPO  # "Get the app" looks where the release came from
    assert (dest / "scripts" / "deploy.sh").stat().st_mode & 0o111
    assert (dest / "lambda.zip").is_file()
    assert (dest / "project.env").read_text() == "PROJECT_NAME=customer\n"
    assert json.loads((dest / "release.json").read_text())["version"] == "v1.0.0"

    # Second run: same release already there, no download; project.env refreshed.
    gh.calls.clear()
    (root / "project.env").write_text("PROJECT_NAME=changed\n")
    rel.fetch_release(root, dest, gh)
    assert gh.calls == []
    assert (dest / "project.env").read_text() == "PROJECT_NAME=changed\n"


def test_fetch_and_upgrade_ignore_the_apps_of_a_release(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1")
    for release in gh.releases:
        for app in APPS:
            for name in (app, app + ".sha256"):
                url = f"https://api.github.com/repos/{REPO}/releases/assets/{release['tag_name']}/{name}"
                release["assets"].insert(0, {"name": name, "url": url})  # not served: asking for one fails
    root = customer_repo(tmp_path)
    rel.fetch_release(root, root / ".release", gh)
    assert rel.check_upgrade(root, gh)[0]["version"] == "v1.0.1"
    assert not list(root.rglob("Crew-Room*"))
    assert not [url for url in gh.calls if "Crew-Room" in url]


def test_fetch_checks_the_pinned_sha256(tmp_path):
    gh = FakeGitHub()
    out = gh.add_built(tmp_path, "v1.0.0")
    good = hashlib.sha256((out / "devops-agent-v1.0.0.tar.gz").read_bytes()).hexdigest()
    root = customer_repo(tmp_path, sha256=good)
    rel.fetch_release(root, root / ".release", gh)

    root2 = customer_repo(tmp_path / "other", sha256="0" * 64)
    with pytest.raises(rel.ReleaseError, match="sha256= in VERSION"):
        rel.fetch_release(root2, root2 / ".release", gh)
    assert not (root2 / ".release").exists()


def test_fetch_refuses_a_bundle_that_does_not_match_its_checksum_asset(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    url = next(u for u in gh.assets if u.endswith(".tar.gz.sha256"))
    gh.assets[url] = b"1" * 64 + b"  devops-agent-v1.0.0.tar.gz\n"
    root = customer_repo(tmp_path)
    with pytest.raises(rel.ReleaseError, match=r"\.sha256"):
        rel.fetch_release(root, root / ".release", gh)


def test_fetch_refuses_entries_outside_the_bundle(tmp_path):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        info = tarfile.TarInfo("devops-agent-v1.0.0/../../evil")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    data = raw.getvalue()
    gh = FakeGitHub()
    gh.add("v1.0.0", {"devops-agent-v1.0.0.tar.gz": data,
                      "devops-agent-v1.0.0.tar.gz.sha256": hashlib.sha256(data).hexdigest().encode()})
    root = customer_repo(tmp_path)
    with pytest.raises(rel.ReleaseError, match="unexpected entry"):
        rel.fetch_release(root, root / ".release", gh)


def test_fetch_switches_release_and_keeps_local_bootstrap_state(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1")
    root = customer_repo(tmp_path)
    dest = root / ".release"
    rel.fetch_release(root, dest, gh)
    (dest / "terraform/bootstrap/terraform.tfstate").write_text("{}")
    (dest / "stale-file").write_text("x")
    (root / "VERSION").write_text(f"repository={REPO}\nversion=v1.0.1\n")
    rel.fetch_release(root, dest, gh)
    assert json.loads((dest / "release.json").read_text())["version"] == "v1.0.1"
    assert (dest / "terraform/bootstrap/terraform.tfstate").read_text() == "{}"
    assert not (dest / "stale-file").exists()


def test_build_lambda_unpacks_the_release_package(tmp_path):
    """In a release bundle, scripts/build_lambda.sh unpacks lambda.zip instead of building."""
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    root = customer_repo(tmp_path)
    dest = root / ".release"
    rel.fetch_release(root, dest, gh)
    for script in ("lib.sh", "build_lambda.sh"):
        shutil.copy(ROOT / "scripts" / script, dest / "scripts" / script)
    run = subprocess.run(["bash", str(dest / "scripts" / "build_lambda.sh")], capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "PYTHON": sys.executable})
    assert run.returncode == 0, run.stderr
    assert "unpacked from the release" in run.stderr
    assert (dest / "build/lambda/devops_agent_lambdas/app.py").read_text() == "code\n"


# --- starter: check (upgrade pull requests) ------------------------------------------


def test_up_to_date(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add("v1.1.0", {}, draft=True)
    gh.add("v1.0.1", {}, prerelease=True)
    gh.add("nightly", {})
    root = customer_repo(tmp_path)
    plan, body, version_text, _ = rel.check_upgrade(root, gh)
    assert plan == {} and body == ""
    assert version_text == (root / "VERSION").read_text()


def test_patch_upgrade_auto_merges(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    out = gh.add_built(tmp_path, "v1.0.1", body="Fixed the thing.")
    root = customer_repo(tmp_path)
    plan, body, version_text, _ = rel.check_upgrade(root, gh)
    assert plan["version"] == "v1.0.1" and plan["level"] == "patch"
    assert plan["auto_merge"] is True and plan["bootstrap_required"] is False
    assert plan["labels"] == ["upgrade", "upgrade:patch", "auto-merge"]
    assert plan["branch"] == "upgrade/devops-agent-v1.0.1"
    assert "Fixed the thing." in body and "merges by itself" in body
    assert "must run the bootstrap" not in body
    sha = hashlib.sha256((out / "devops-agent-v1.0.1.tar.gz").read_bytes()).hexdigest()
    assert f"version=v1.0.1\nsha256={sha}" in version_text
    assert version_text.startswith("# The release this repository deploys.")


def test_minor_and_major_upgrades_wait_for_review(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", body="patch notes")
    gh.add_built(tmp_path, "v1.1.0", body="minor notes")
    root = customer_repo(tmp_path)
    plan, body, _, _ = rel.check_upgrade(root, gh)
    assert plan["version"] == "v1.1.0" and plan["level"] == "minor"
    assert plan["auto_merge"] is False
    assert plan["labels"] == ["upgrade", "upgrade:minor", "needs-review"]
    # Notes of every release being skipped, newest first.
    assert body.index("minor notes") < body.index("patch notes")

    gh.add_built(tmp_path, "v2.0.0")
    plan, _, _, _ = rel.check_upgrade(root, gh)
    assert plan["level"] == "major" and plan["auto_merge"] is False


def test_bootstrap_change_never_auto_merges(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", bootstrap_tf="# bootstrap v2\n")
    root = customer_repo(tmp_path)
    plan, body, _, _ = rel.check_upgrade(root, gh)
    assert plan["level"] == "patch"
    assert plan["bootstrap_required"] is True and plan["auto_merge"] is False
    assert "needs-bootstrap" in plan["labels"] and "auto-merge" not in plan["labels"]
    assert "run the bootstrap first" in plan["title"]
    assert "must run the bootstrap again before this is merged" in body
    assert "make bootstrap" in body and "never auto-merges" in body


def test_bootstrap_change_in_a_skipped_release_is_noticed(tmp_path):
    """v1.0.1 changed the bootstrap and v1.0.2 changed it back: the flag still counts."""
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", changed=True)
    gh.add_built(tmp_path, "v1.0.2")
    root = customer_repo(tmp_path)
    plan, body, _, _ = rel.check_upgrade(root, gh)
    assert plan["version"] == "v1.0.2" and plan["bootstrap_required"] is True
    assert "v1.0.1" in body


@pytest.mark.parametrize("skipped", [False, True])
def test_another_model_for_help_waits_for_the_administrator(tmp_path, skipped):
    """AWS turns each model on separately, so a patch with another one must not install itself."""
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", help_models=["sonnet"])
    if skipped:
        gh.add_built(tmp_path, "v1.0.2")
    plan, body, _, _ = rel.check_upgrade(customer_repo(tmp_path), gh)
    assert plan["level"] == "patch" and plan["bootstrap_required"] is False and plan["auto_merge"] is False
    assert plan["labels"] == ["upgrade", "upgrade:patch", "needs-review"]
    assert "make bootstrap ONLY=help-models" in body.split("## Release notes")[0]
    assert rel.MERGES_ITSELF not in body and plan["branch"] in body


def test_the_full_bootstrap_covers_another_model_for_help(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", bootstrap_tf="# bootstrap v2\n", help_models=["sonnet"])
    plan, body, _, _ = rel.check_upgrade(customer_repo(tmp_path), gh)
    assert "needs-bootstrap" in plan["labels"] and "ONLY=help-models" not in body.split("## Release notes")[0]


def test_unknown_bootstrap_digest_counts_as_required(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.1")  # the pinned v1.0.0 release no longer exists
    root = customer_repo(tmp_path)
    plan, _, _, _ = rel.check_upgrade(root, gh)
    assert plan["bootstrap_required"] is True and plan["auto_merge"] is False


def test_cli_check_writes_the_pull_request_files(tmp_path, monkeypatch, capsys):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1")
    root = customer_repo(tmp_path)
    monkeypatch.setattr(rel, "ROOT", root)
    monkeypatch.setattr(rel, "http_fetcher", lambda tok: gh)
    monkeypatch.setattr(rel, "token", lambda: None)
    assert rel.main(["check", "--out", str(tmp_path / "up")]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["version"] == "v1.0.1"
    assert "version=v1.0.1" in (tmp_path / "up" / "VERSION").read_text()
    assert (tmp_path / "up" / "pr-body.md").read_text().startswith("Upgrades the deployed release")


def test_upgrade_updates_the_starter_files_that_changed(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", starter={"Makefile": "fetch:\nnew-target:\n"})
    root = customer_repo(tmp_path)
    plan, body, _, files = rel.check_upgrade(root, gh)
    assert plan["starter_files"] == ["Makefile"] and plan["edited_files"] == []
    assert files == {"Makefile": (b"fetch:\nnew-target:\n", 0o644)}
    assert plan["auto_merge"] is True
    assert "## Starter files" in body and "- `Makefile` (updated)\n" in body


def test_upgrade_that_replaces_a_local_edit_waits_for_review(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", starter={"Makefile": "fetch:\nnew-target:\n"})
    root = customer_repo(tmp_path)
    (root / "Makefile").write_text("fetch:\nour-own-target:\n")
    plan, body, _, _ = rel.check_upgrade(root, gh)
    assert plan["edited_files"] == ["Makefile"]
    assert plan["auto_merge"] is False and "needs-review" in plan["labels"]
    assert "`Makefile` (updated, edited here" in body


def test_upgrade_keeps_an_edit_to_a_file_the_release_did_not_change(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", starter={"scripts/release.py": "#!/usr/bin/env python3\n# v1.0.1\n"})
    root = customer_repo(tmp_path)
    (root / "Makefile").write_text("fetch:\nour-own-target:\n")
    plan, _, _, files = rel.check_upgrade(root, gh)
    assert plan["starter_files"] == ["scripts/release.py"] and "Makefile" not in files
    assert plan["edited_files"] == [] and plan["auto_merge"] is True


def test_upgrade_removes_a_starter_file_the_release_dropped(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", starter={".github/workflows/upgrade.yml": None})
    root = customer_repo(tmp_path)
    plan, _, _, files = rel.check_upgrade(root, gh)
    assert plan["removed_files"] == [".github/workflows/upgrade.yml"] and files == {}
    assert plan["auto_merge"] is True

    (root / ".github/workflows/upgrade.yml").write_text("name: ours\n")
    plan, body, _, _ = rel.check_upgrade(root, gh)
    assert plan["edited_files"] == [".github/workflows/upgrade.yml"] and plan["auto_merge"] is False
    assert "`.github/workflows/upgrade.yml` (removed, edited here" in body


def test_upgrade_without_the_pr_token_leaves_workflow_files_for_a_person(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0", starter={".github/workflows/ci.yml": "name: ci\n"})
    gh.add_built(tmp_path, "v1.0.1", starter={".github/workflows/upgrade.yml": "name: new\n",
                                              ".github/workflows/ci.yml": None})
    root = customer_repo(tmp_path)
    (root / ".github/workflows/ci.yml").write_text("name: ci\n")
    plan, body, _, _ = rel.check_upgrade(root, gh, has_pr_token=False)
    assert plan["left_out_files"] == [".github/workflows/ci.yml", ".github/workflows/upgrade.yml"]
    assert plan["auto_merge"] is False and "needs-review" in plan["labels"]
    assert "> - `.github/workflows/ci.yml`: delete it" in body


def test_a_workflow_file_an_earlier_upgrade_left_out_counts_as_outdated_not_edited(tmp_path):
    """v1.0.1 was merged without its workflow change: the copy here is still
    v1.0.0's, which is no edit to keep."""
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", starter={".github/workflows/upgrade.yml": "name: v1.0.1\n"})
    gh.add_built(tmp_path, "v1.0.2", starter={".github/workflows/upgrade.yml": "name: v1.0.2\n"})
    root = customer_repo(tmp_path, version="v1.0.1")
    plan, body, _, _ = rel.check_upgrade(root, gh)
    assert plan["starter_files"] == [".github/workflows/upgrade.yml"]
    assert plan["outdated_files"] == [".github/workflows/upgrade.yml"] and plan["edited_files"] == []
    assert plan["auto_merge"] is True
    assert "the copy here was from an older release" in body


def test_upgrade_to_a_release_without_a_starter_archive_changes_only_version(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", starter={"Makefile": "changed:\n"}, with_starter=False)
    root = customer_repo(tmp_path)
    plan, body, _, files = rel.check_upgrade(root, gh)
    assert plan["starter_files"] == [] and files == {}
    assert "## Starter files" not in body


def test_fetch_drops_a_project_env_left_from_an_earlier_checkout(tmp_path):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    root = customer_repo(tmp_path)
    (root / "project.env").write_text("PROJECT_NAME=old\n")
    dest = root / ".release"
    rel.fetch_release(root, dest, gh)
    (root / "project.env").unlink()
    rel.fetch_release(root, dest, gh)
    assert not (dest / "project.env").exists()


def test_cli_check_writes_the_starter_files_with_their_mode(tmp_path, monkeypatch, capsys):
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", starter={"Makefile": "fetch:\nnew-target:\n",
                                              "scripts/release.py": "#!/usr/bin/env python3\n# v1.0.1\n"})
    root = customer_repo(tmp_path)
    monkeypatch.setattr(rel, "ROOT", root)
    monkeypatch.setattr(rel, "http_fetcher", lambda tok: gh)
    monkeypatch.setattr(rel, "token", lambda: None)
    out = tmp_path / "up"
    assert rel.main(["check", "--out", str(out)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert json.loads((out / "plan.json").read_text()) == plan
    assert plan["starter_files"] == ["Makefile", "scripts/release.py"]
    assert (out / "starter" / "Makefile").read_text() == "fetch:\nnew-target:\n"
    assert (out / "starter" / "scripts" / "release.py").stat().st_mode & 0o111


# --- starter: open-pr ----------------------------------------------------------------


class FakeGh:
    """Records git and gh commands and answers the ones whose output is read."""

    def __init__(self, existing: list | None = None, open_upgrades: list | None = None, merge_fails=False,
                 required: tuple[str, ...] | None = ("Tests", rel.REQUIRED_CHECK)):
        self.existing = existing or []
        self.open_upgrades = open_upgrades or []
        self.merge_fails = merge_fails
        self.required = required  # the checks a ruleset requires on the branch; None: GitHub refuses to say
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str]) -> str:
        self.commands.append(command)
        if command[:3] == ["gh", "pr", "list"]:
            return json.dumps(self.existing if "--head" in command else self.open_upgrades)
        if command[:3] == ["gh", "pr", "create"]:
            return "https://github.com/acme/infra/pull/7\n"
        if command[:2] == ["gh", "api"]:
            assert command[2] == "repos/{owner}/{repo}/rules/branches/main?per_page=100"
            if self.required is None:
                raise subprocess.CalledProcessError(1, command)
            checks = {"required_status_checks": [{"context": name} for name in self.required]}
            return json.dumps([{"type": "deletion"}, {"type": "required_status_checks", "parameters": checks}])
        if command[:3] == ["gh", "pr", "merge"] and self.merge_fails:
            raise subprocess.CalledProcessError(1, command)
        return ""

    def ran(self, *prefix: str) -> list[list[str]]:
        return [c for c in self.commands if c[: len(prefix)] == list(prefix)]


def planned_upgrade(tmp_path: Path, starter: dict[str, str | None] | None = None,
                    has_pr_token: bool = True) -> tuple[Path, Path]:
    gh = FakeGitHub()
    gh.add_built(tmp_path, "v1.0.0")
    gh.add_built(tmp_path, "v1.0.1", starter=starter)
    root = customer_repo(tmp_path)
    out = tmp_path / "up"
    rel.write_plan(out, *rel.check_upgrade(root, gh, has_pr_token))
    return root, out


def test_open_pr_commits_version_and_starter_files_and_closes_older_upgrades(tmp_path):
    root, out = planned_upgrade(tmp_path, {"Makefile": "fetch:\nnew-target:\n", ".github/workflows/upgrade.yml": "name: new\n"})
    gh = FakeGh(open_upgrades=[{"number": 3, "headRefName": "upgrade/devops-agent-v1.0.0"},
                               {"number": 7, "headRefName": "upgrade/devops-agent-v1.0.1"}])
    url = rel.open_pr(root, out, "main", has_pr_token=True, run=gh)
    assert url == "https://github.com/acme/infra/pull/7"
    assert "version=v1.0.1" in (root / "VERSION").read_text()
    assert (root / "Makefile").read_text() == "fetch:\nnew-target:\n"
    assert (root / ".github/workflows/upgrade.yml").read_text() == "name: new\n"
    assert gh.ran("git", "add") == [["git", "add", "--all", "--", "VERSION", ".github/workflows/upgrade.yml", "Makefile"]]
    assert gh.ran("git", "switch") == [["git", "switch", "-c", "upgrade/devops-agent-v1.0.1"]]
    assert len(gh.ran("gh", "label", "create")) == len(rel.LABELS)
    (create,) = gh.ran("gh", "pr", "create")
    assert create[create.index("--label") + 1] == "upgrade,upgrade:patch,auto-merge"
    assert gh.ran("gh", "pr", "merge") == [["gh", "pr", "merge", url, "--auto", "--squash", "--delete-branch"]]
    assert gh.ran("gh", "pr", "edit") == gh.ran("gh", "pr", "comment") == []
    assert gh.ran("gh", "pr", "close") == [["gh", "pr", "close", "3", "--delete-branch", "--comment", f"Superseded by {url}"]]


def test_open_pr_does_nothing_when_a_pull_request_for_the_release_exists(tmp_path):
    root, out = planned_upgrade(tmp_path)
    gh = FakeGh(existing=[{"number": 5}])
    assert rel.open_pr(root, out, "main", has_pr_token=True, run=gh) is None
    assert len(gh.commands) == 1
    assert "version=v1.0.0" in (root / "VERSION").read_text()


def test_open_pr_does_nothing_when_up_to_date(tmp_path):
    out = tmp_path / "up"
    rel.write_plan(out, {}, "", "", {})
    gh = FakeGh()
    assert rel.open_pr(tmp_path, out, "main", has_pr_token=True, run=gh) is None
    assert gh.commands == []


def test_open_pr_with_the_default_token_leaves_workflow_files_out_and_waits_for_review(tmp_path, capsys):
    root, out = planned_upgrade(tmp_path, {".github/workflows/upgrade.yml": "name: new\n"}, has_pr_token=False)
    gh = FakeGh()
    rel.open_pr(root, out, "main", has_pr_token=False, run=gh)
    assert (root / ".github/workflows/upgrade.yml").read_text() == "name: upgrade\n"
    assert gh.ran("git", "add") == [["git", "add", "--all", "--", "VERSION"]]
    (create,) = gh.ran("gh", "pr", "create")
    assert create[create.index("--label") + 1] == "upgrade,upgrade:patch,needs-review"
    assert gh.ran("gh", "pr", "merge") == []
    body = (out / "pr-body.md").read_text()
    warning = body.index("[!WARNING]")
    assert warning < body.index("## Release notes")
    assert body.index("> - `.github/workflows/upgrade.yml`: copy it", warning) < body.index("## Starter files")
    assert "default token" in capsys.readouterr().err


def says_a_person_merges(gh, out, why):
    """The pull request itself no longer promises to merge: its text, its label and a comment."""
    (edit,), (comment,) = gh.ran("gh", "pr", "edit"), gh.ran("gh", "pr", "comment")
    url = "https://github.com/acme/infra/pull/7"
    assert edit == ["gh", "pr", "edit", url, "--body-file", str(out / "pr-body.md"),
                    "--remove-label", "auto-merge", "--add-label", "needs-review"]
    body = (out / "pr-body.md").read_text()
    assert comment[:5] == ["gh", "pr", "comment", url, "--body"] and comment[5] in body
    assert why in comment[5] and "merge it yourself" in comment[5] and "`make github-setup`" in comment[5]
    assert "merges by itself once" not in body and "## Release notes" in body


def test_open_pr_reports_a_failure_to_enable_auto_merge(tmp_path, capsys):
    root, out = planned_upgrade(tmp_path)
    gh = FakeGh(merge_fails=True)
    rel.open_pr(root, out, "main", has_pr_token=True, run=gh)
    assert "auto-merge could not be enabled" in capsys.readouterr().err
    says_a_person_merges(gh, out, "auto-merge could not be enabled")


@pytest.mark.parametrize("required", [(), ("Tests",), None])
def test_open_pr_leaves_auto_merge_off_when_the_check_is_not_required(tmp_path, capsys, required):
    """`gh pr merge --auto` merges at once when nothing is required: no check, no plan."""
    root, out = planned_upgrade(tmp_path)
    gh = FakeGh(required=required)
    assert rel.open_pr(root, out, "main", has_pr_token=True, run=gh)
    assert gh.ran("gh", "pr", "create") and gh.ran("gh", "pr", "merge") == []
    assert "auto-merge is left off" in capsys.readouterr().err
    says_a_person_merges(gh, out, "is not required on main")


def test_a_patch_without_the_pr_token_waits_for_a_person(tmp_path):
    """Its checks do not start, so auto-merge would wait forever while the label says "nothing to do"."""
    root, out = planned_upgrade(tmp_path, has_pr_token=False)
    gh = FakeGh()
    rel.open_pr(root, out, "main", has_pr_token=False, run=gh)
    (create,) = gh.ran("gh", "pr", "create")
    assert create[create.index("--label") + 1] == "upgrade,upgrade:patch,needs-review"
    assert gh.ran("gh", "pr", "merge") == []
    body = (out / "pr-body.md").read_text()
    assert "Close and reopen this pull request" in body and "merges by itself" not in body


def test_the_check_an_upgrade_waits_for_is_the_one_github_setup_requires():
    assert f'REQUIRED_CHECK="{rel.REQUIRED_CHECK}"' in (ROOT / "starter" / "Makefile").read_text()
    assert f"'{rel.REQUIRED_CHECK}'" in (ROOT / "starter/.github/workflows/ci.yml").read_text()


def test_open_pr_deletes_the_starter_files_the_release_removed(tmp_path):
    root, out = planned_upgrade(tmp_path, {".github/workflows/upgrade.yml": None})
    gh = FakeGh()
    rel.open_pr(root, out, "main", has_pr_token=True, run=gh)
    assert not (root / ".github/workflows/upgrade.yml").exists()
    assert gh.ran("git", "add") == [["git", "add", "--all", "--", "VERSION", ".github/workflows/upgrade.yml"]]
    assert "- `.github/workflows/upgrade.yml` (removed)" in (out / "pr-body.md").read_text()


# --- a real bundle, run like a customer -------------------------------------------------


def test_scripts_run_from_a_real_bundle_fetched_by_the_starter(tmp_path):
    """Build a bundle from this repository, fetch it with the starter and run
    its scripts there, without src/ (what every customer has)."""
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True).stdout.split()
    if not tracked:
        pytest.skip("not a git checkout")
    lam = tmp_path / "lambda"
    shutil.copytree(ROOT / "src" / "devops_agent_lambdas", lam / "devops_agent_lambdas",
                    ignore=shutil.ignore_patterns("__pycache__"))
    out = tmp_path / "dist"
    pkg.build("v9.9.9", ROOT, tracked, lam, out)

    with tarfile.open(out / "devops-agent-starter-v9.9.9.tar.gz") as tar:
        tar.extractall(tmp_path, filter="data")
    root = tmp_path / "devops-agent-starter-v9.9.9"
    shutil.copy(ROOT / "project.env.example", root / "project.env")
    gh = FakeGitHub()
    name = "devops-agent-v9.9.9.tar.gz"
    gh.add("v9.9.9", {name: (out / name).read_bytes(), name + ".sha256": (out / (name + ".sha256")).read_bytes()})
    version = root / "VERSION"
    version.write_text(re.sub(r"(?m)^repository=.*$", f"repository={REPO}", version.read_text()))
    dest = root / ".release"
    rel.fetch_release(root, dest, gh)
    assert not (dest / "src" / "devops_agent_lambdas").exists()
    # The template for another AWS account is read by the crew room's Lambda.
    assert "devops_agent_lambdas/crew/account.yaml" in zipfile.ZipFile(dest / "lambda.zip").namelist()

    def run(*command: str) -> subprocess.CompletedProcess:
        return subprocess.run(command, cwd=dest, capture_output=True, text=True)

    assert run(sys.executable, "scripts/config.py", "validate").returncode == 0
    smoke = run(sys.executable, "scripts/smoke_test.py", "--help")
    assert smoke.returncode == 0, smoke.stderr
    help_lines = re.sub(r"\x1b\[[0-9;]*m", "", run("make", "help").stdout).splitlines()
    targets = {line.split()[0] for line in help_lines}
    assert {"config", "bootstrap", "deploy", "smoke-test"} <= targets
    assert not targets & {"test", "crew-dev"}
