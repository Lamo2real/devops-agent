"""code_reader: what a model may see of a project's code, against a GitHub in memory."""

import base64
import json
import re
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from memory_db import db  # noqa: F401 - the db fixture

from devops_agent_lambdas import code_reader, github_app, notify

CONTRACT = json.loads((Path(__file__).parent / "fixtures" / "model_contract.json").read_text())
EVENTS = CONTRACT["events"]["codeReader"]
AGENT = EVENTS["read"]["in"]["read"]["agent_id"]
COMMIT = EVENTS["read"]["in"]["read"]["commit"]
BASE = "https://api.github.com/repos/acme-ab/orders"
FILE, PROGRAM, LINK, SUBMODULE = "100644", "100755", "120000", "160000"
KEY = "AKIA" + "Q" * 16


class GitHub:
    def __init__(self, files):
        self.files = files  # {path: (mode, bytes)}
        self.calls, self.truncated, self.fail = [], False, {}

    def level(self, folder):
        out = {}
        for path, (mode, data) in self.files.items():
            if path.startswith(folder):
                name, _, more = path[len(folder):].partition("/")
                out[name] = ({"path": name, "mode": "040000", "type": "tree", "sha": f"tree:{folder}{name}/"} if more else
                             {"path": name, "mode": mode, "type": "commit" if mode == SUBMODULE else "blob",
                              "sha": f"blob:{path}", "size": len(data)})
        return list(out.values())

    def __call__(self, method, url, token, body=None):
        self.calls.append((method, url, token, body))
        for part, error in self.fail.items():
            if part in url:
                raise error
        if url.endswith("/access_tokens"):
            return {"token": "inst-token"}
        assert method == "GET" and url.startswith(BASE), (method, url)
        path = url[len(BASE):]
        if path == "/installation":
            return {"id": 99}
        if path == "":
            return {"default_branch": "main"}
        if path == "/git/ref/heads/main":
            return {"object": {"sha": COMMIT}}
        if path == f"/git/trees/{COMMIT}?recursive=1":
            return {"truncated": self.truncated, "tree": [{"path": "terraform", "mode": "040000", "type": "tree"}, *(
                {"path": p, "mode": m, "type": "blob"} for p, (m, _) in self.files.items())]}
        if path == f"/git/trees/{COMMIT}":
            return {"tree": self.level("")}
        if path.startswith("/git/trees/tree:"):
            return {"tree": self.level(path[len("/git/trees/tree:"):])}
        if path.startswith("/git/blobs/blob:"):
            data = self.files[path[len("/git/blobs/blob:"):]][1]
            return {"encoding": "base64", "content": base64.encodebytes(data).decode(), "size": len(data)}
        raise AssertionError(url)


class Secrets:
    def __init__(self, value):
        self.value = value

    def get_secret_value(self, SecretId):
        assert SecretId == "arn:secret"
        if self.value is None:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "x"}}, "GetSecretValue")
        return {"SecretString": self.value}


@pytest.fixture
def hub(db, monkeypatch):  # noqa: F811
    hub = GitHub({
        "README.md": (FILE, b"# Orders\n"),
        "terraform/storage.tf": (FILE, b"resource ..."),
        "terraform/run.sh": (PROGRAM, b"#!/bin/sh\n"),
        "terraform-old/a.tf": (FILE, b"old"),
        "terraform/prod.tfstate": (FILE, b"{}"),
        ".env": (FILE, b"A=1"),
        "link.tf": (LINK, b".env"),
        "folder-link": (LINK, b"terraform"),
        "vendor": (SUBMODULE, b""),
    })
    monkeypatch.setenv("GITHUB_OWNER", "acme-ab")
    monkeypatch.setenv("GITHUB_SECRET_ARN", "arn:secret")
    monkeypatch.setattr(github_app, "http", hub)
    monkeypatch.setattr(code_reader, "_CLIENTS", {"table": db, "secretsmanager": Secrets('{"token": "github_pat_x"}')})
    project(db, "orders")
    return hub


def project(db, *names):  # noqa: F811
    db.items[("AGENT", AGENT)] = {"pk": "AGENT", "sk": AGENT, "applied": {"repos": {n: {"associationId": "a"} for n in names}}}


def ls(under="", commit=COMMIT, agent=AGENT, **more):
    return code_reader.handler({"list": {"agent_id": agent, "commit": commit, "under": under, **more}})


def cat(path, commit=COMMIT, agent=AGENT, **more):
    return code_reader.handler({"read": {"agent_id": agent, "commit": commit, "path": path, **more}})


def no(code):
    assert code in EVENTS["codes"]
    return {"ok": False, "code": code}


def test_the_answers_have_the_shape_of_the_contract(hub):
    hub.files = {"terraform/storage.tf": (FILE, b"resource ...")}
    assert code_reader.handler(EVENTS["list"]["in"]) == EVENTS["list"]["out"]
    assert code_reader.handler(EVENTS["read"]["in"]) == EVENTS["read"]["out"]
    assert no("not-allowed") == EVENTS["failed"]
    assert (code_reader.PATHS_MOST, code_reader.TEXT_MOST) == (EVENTS["pathsMost"], EVENTS["textMost"])
    assert set(EVENTS["refusedPaths"]) <= {p.pattern for p in code_reader.REFUSED}
    assert all(p.flags & re.IGNORECASE for p in code_reader.REFUSED)


def test_the_list_leaves_out_links_submodules_and_files_with_secrets(hub):
    assert ls()["paths"] == ["README.md", "terraform/storage.tf", "terraform/run.sh", "terraform-old/a.tf"]
    assert ls(".") == ls("") == ls("./")
    for under in ("terraform", "terraform/", "./terraform/"):
        assert ls(under)["paths"] == ["terraform/storage.tf", "terraform/run.sh"]
    assert ls("nothing")["paths"] == []


@pytest.mark.parametrize("under", ["/", "/etc", "..", "../other", "terraform/../..", "a\\b", ".git", ".aws/", ".terraform"])
def test_a_folder_outside_or_with_secrets_is_not_listed(hub, under):
    assert ls(under) == no("not-allowed") and not hub.calls


def test_a_long_list_says_that_it_is_cut(hub):
    hub.files = {f"f{n:04}.tf": (FILE, b"") for n in range(1000)}
    assert ls()["cut"] is False
    hub.truncated = True
    assert ls()["cut"] is True
    hub.truncated = False
    hub.files["one-more.tf"] = (FILE, b"")
    assert ls()["cut"] is True and len(ls()["paths"]) == 1000


@pytest.mark.parametrize("path", [
    ".env", ".ENV", "app/.env.production", "app/.env-local", "prod.env", ".envrc", "terraform.tfstate", "a/x.tfstate.backup",
    ".terraform/modules/x.tf", "tls/server.pem", "tls/SERVER.KEY", "a.p12", "a.pfx", "a.jks", "a.keystore", "a.ppk",
    "id_rsa", "ssh/id_ed25519.pub", ".git/config", ".netrc", "web/.npmrc", ".pypirc", "home/.aws/credentials",
    "/etc/passwd", "../other/a.tf", "a/../.env", "a\\b", "./.env", " .env "])
def test_files_that_can_hold_secrets_are_refused_before_github_is_asked(hub, path):
    assert cat(path) == no("not-allowed") and not hub.calls


@pytest.mark.parametrize("path", ["environment.tf", "src/env.py", "keys.tf", "monkey.py", ".github/workflows/ci.yml", ".gitignore",
                                  "docs/tfstate.md", "terraform/main.tf"])
def test_ordinary_files_are_allowed(path):
    assert code_reader.allowed(path)


@pytest.mark.parametrize("path,code", [
    ("link.tf", "link"), ("folder-link", "link"), ("folder-link/storage.tf", "link"), ("vendor", "not-found"),
    ("vendor/a.tf", "not-found"), ("terraform", "not-found"), ("README.md/x", "not-found"), ("nope.tf", "not-found"),
    ("terraform//storage.tf", "not-found"), ("", "not-found")])
def test_links_are_never_followed_and_only_files_are_read(hub, path, code):
    assert cat(path) == no(code)
    assert not [c for c in hub.calls if "/blobs/" in c[1]]


def test_the_text_is_redacted_before_it_is_cut(hub):
    text = "x" * (code_reader.TEXT_MOST - 10) + f"\n{KEY}\npassword = \"hunter2-hunter2\"\n"
    hub.files["a.tf"] = (FILE, text.encode())
    out = cat("a.tf")
    assert out["cut"] and len(out["text"]) == code_reader.TEXT_MOST and "AKIA" not in out["text"]
    hub.files["a.tf"] = (FILE, text[-60:].encode())
    out = cat("a.tf")
    assert not out["cut"] and KEY not in out["text"] and "hunter2" not in out["text"] and notify.REMOVED in out["text"]


def test_big_files_and_files_that_are_not_text(hub):
    hub.files.update({"big.txt": (FILE, b"x" * (code_reader.BYTES_MOST + 1)), "a.png": (FILE, b"\x89PNG\xff"), "b.bin": (FILE, b"a\0b")})
    assert cat("big.txt") == no("too-large") and not [c for c in hub.calls if "/blobs/" in c[1]]
    assert cat("a.png") == cat("b.bin") == no("not-text")


def test_without_a_commit_it_is_the_newest_of_the_default_branch(hub):
    assert ls(commit="")["commit"] == cat("README.md", commit="")["commit"] == COMMIT
    hub.calls.clear()
    for commit in ("main", "HEAD", COMMIT + "/../../../other", COMMIT[:7], COMMIT + "\n"):
        assert ls(commit=commit) == cat("README.md", commit=commit) == no("not-found")
    assert not hub.calls


def test_only_the_project_of_the_agent_is_read(hub, db):  # noqa: F811
    assert ls(repo="secret-project", full_name="other/x")["ok"]
    assert all(c[1].startswith(BASE) for c in hub.calls)
    hub.calls.clear()
    assert ls(agent="f" * 32) == ls(agent="") == ls(agent=None) == no("no-project")
    project(db)
    assert ls() == cat("README.md") == no("no-project")
    project(db, "orders", "billing")
    assert ls() == no("no-project")
    db.items[("AGENT", AGENT)] = {"pk": "AGENT", "sk": AGENT, "repos": ["orders"]}  # wanted, not given to it yet
    assert ls() == no("no-project") and not hub.calls


@pytest.mark.parametrize("value", [None, "", "not json", "[]", "{}", '{"app_id": "1"}'])
def test_without_a_key_it_says_so(hub, value):
    code_reader._CLIENTS["secretsmanager"] = Secrets(value)
    assert ls() == no("no-key") and not hub.calls


def test_a_private_key_that_cannot_be_read_is_no_key(hub):
    code_reader._CLIENTS["secretsmanager"] = Secrets('{"app_id": "1", "private_key": "pem"}')
    assert ls() == no("no-key")


def test_the_app_asks_for_reading_only(hub, monkeypatch):
    monkeypatch.setattr(github_app, "app_jwt", lambda app_id, pem: "jwt")
    code_reader._CLIENTS["secretsmanager"] = Secrets('{"app_id": "1", "private_key": "pem"}')
    assert cat("README.md")["text"] == "# Orders\n"
    assert [c for c in hub.calls if c[0] != "GET"] == [("POST", "https://api.github.com/app/installations/99/access_tokens", "jwt", {
        "repositories": ["orders"], "permissions": {"contents": "read"}})]
    assert {c[2] for c in hub.calls[2:]} == {"inst-token"}


def test_with_a_stored_token_only_get_is_sent(hub):
    assert ls()["ok"] and cat("README.md")["ok"]
    assert {(c[0], c[2]) for c in hub.calls} == {("GET", "github_pat_x")}


@pytest.mark.parametrize("status,code", [(429, "busy"), (502, "busy"), (401, "refused"), (403, "refused"), (404, "refused"),
                                         (409, "not-found"), (422, "not-found")])
def test_an_error_of_github_is_an_answer(hub, status, code):
    hub.fail["/git/trees/"] = github_app.GitHubError("GitHub answered", status)
    assert ls() == cat("README.md") == no(code)


def test_no_answer_from_github_is_busy(hub, monkeypatch):
    monkeypatch.undo()

    def down(*args, **kwargs):
        raise TimeoutError("timed out")
    monkeypatch.setattr(github_app.urllib.request, "urlopen", down)
    with pytest.raises(github_app.GitHubError) as error:
        github_app.http("GET", BASE, "t")
    assert code_reader.code_of(error.value) == "busy"


def test_anything_else_is_not_an_order(hub):
    with pytest.raises(ValueError):
        code_reader.handler({"write": {"agent_id": AGENT}})
    assert not hub.calls
