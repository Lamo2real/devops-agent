"""github_app: RS256 signing checked by openssl, and the pull request flow against an
in-memory GitHub that refuses anything but fix branches."""

import base64
import json
import shutil
import subprocess

import pytest

from devops_agent_lambdas import github_app as gh

openssl = shutil.which("openssl")


@pytest.mark.skipif(not openssl, reason="openssl not installed")
@pytest.mark.parametrize("pkcs8", [False, True])
def test_app_jwt_is_a_valid_rs256_signature(tmp_path, pkcs8):
    key = tmp_path / "key.pem"
    subprocess.run([openssl, "genrsa", "-traditional" if not pkcs8 else "-quiet", "-out", str(key), "2048"]
                   if not pkcs8 else [openssl, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                                      "-out", str(key)], check=True, capture_output=True)
    pem = key.read_text()
    assert ("BEGIN PRIVATE KEY" in pem) == pkcs8
    token = gh.app_jwt("12345", pem, now=1_800_000_000)
    header, claims, signature = token.split(".")
    pad = lambda s: s + "=" * (-len(s) % 4)  # noqa: E731
    assert json.loads(base64.urlsafe_b64decode(pad(claims))) == {"iat": 1_799_999_940, "exp": 1_800_000_540, "iss": "12345"}
    (tmp_path / "msg").write_bytes(f"{header}.{claims}".encode())
    (tmp_path / "sig").write_bytes(base64.urlsafe_b64decode(pad(signature)))
    subprocess.run([openssl, "rsa", "-in", str(key), "-pubout", "-out", str(tmp_path / "pub.pem")], check=True, capture_output=True)
    out = subprocess.run([openssl, "dgst", "-sha256", "-verify", str(tmp_path / "pub.pem"), "-signature",
                          str(tmp_path / "sig"), str(tmp_path / "msg")], capture_output=True, text=True)
    assert "Verified OK" in out.stdout


def test_a_key_that_is_not_pem_is_refused():
    with pytest.raises(gh.GitHubError):
        gh.rsa_key("-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END RSA PRIVATE KEY-----")


@pytest.mark.parametrize("pem", [
    "-----BEGIN RSA PRIVATE KEY-----\\nMIIB\\n-----END RSA PRIVATE KEY-----",  # literal \\n, cut short
    "-----BEGIN RSA PRIVATE KEY-----\n!!!not base64!!!\n-----END RSA PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY----------END RSA PRIVATE KEY-----",
    "just some text",
    "",
])
def test_a_broken_key_is_a_github_error_not_a_crash(pem):
    with pytest.raises(gh.GitHubError):
        gh.rsa_key(pem)


@pytest.mark.skipif(not openssl, reason="openssl not installed")
def test_a_key_pasted_with_literal_newlines_still_works(tmp_path):
    key = tmp_path / "key.pem"
    subprocess.run([openssl, "genrsa", "-traditional", "-out", str(key), "2048"], check=True, capture_output=True)
    pem = key.read_text()
    assert gh.rsa_key(pem.replace("\n", "\\n")) == gh.rsa_key(pem)


class FakeGitHub:
    """Enough of the REST API for one repository."""

    def __init__(self, files=None):
        self.files = dict(files or {"terraform/disk.tf": "size = 2\n"})
        self.refs = {"refs/heads/main": "c0"}
        self.commits = {"c0": {"tree": {"sha": "t0"}}}
        self.pulls = []
        self.calls = []

    def __call__(self, method, url, token, body=None):
        self.calls.append((method, url, body))
        path = url.split("/repos/acme-ab/orders-service", 1)[-1]
        if method == "GET" and path == "":
            return {"default_branch": "main"}
        if method == "GET" and path.startswith("/git/ref/heads/"):
            return {"object": {"sha": self.refs["refs/heads/" + path.rsplit("/", 1)[1]]}}
        if method == "GET" and path.startswith("/contents/"):
            name = path[len("/contents/"):].split("?")[0]
            if name not in self.files:
                raise gh.GitHubError("not found", 404)
            return {"type": "file", "encoding": "base64", "content": base64.b64encode(self.files[name].encode()).decode()}
        if method == "GET" and path.startswith("/git/commits/"):
            return self.commits[path.rsplit("/", 1)[1]]
        if method == "GET" and path.startswith("/git/trees/"):
            return {"tree": [{"path": "terraform", "mode": "040000", "sha": "t1"}, {"path": "disk.tf", "mode": "100644"}]}
        if method == "GET" and path.startswith("/pulls?"):
            return [p for p in self.pulls if p["head"] in path.replace("%3A", ":").replace("%2F", "/")]
        if method == "POST" and path == "/git/trees":
            return {"sha": "t2"}
        if method == "POST" and path == "/git/commits":
            self.commits["c1"] = {"tree": {"sha": body["tree"]}}
            return {"sha": "c1"}
        if method == "POST" and path == "/git/refs":
            assert body["ref"].startswith("refs/heads/devops-agent/fix-")
            self.refs[body["ref"]] = body["sha"]
            return {}
        if method == "POST" and path == "/pulls":
            pull = {**body, "number": 7, "html_url": "https://github.com/acme-ab/orders-service/pull/7", "node_id": "PR_1",
                    "head": "acme-ab:" + body["head"]}
            self.pulls.append(pull)
            return pull
        raise AssertionError(f"unexpected {method} {url}")


def test_propose_commits_on_a_fix_branch_and_opens_one_pull_request():
    fake = FakeGitHub()
    repo = gh.Repo("acme-ab/orders-service", "t", fake)
    branch, sha = repo.default_branch()
    text, mode = repo.read("terraform/disk.tf", sha)
    pull = repo.propose("devops-agent/fix-task1", branch, sha, {"terraform/disk.tf": ("size = 4\n", mode)}, "msg", "Bigger disk", "body")
    assert pull["number"] == 7 and pull["base"] == "main" and fake.refs["refs/heads/main"] == "c0"
    tree = next(b for m, u, b in fake.calls if u.endswith("/git/trees") and m == "POST")
    assert tree == {"base_tree": "t0", "tree": [{"path": "terraform/disk.tf", "mode": "100644", "type": "blob", "content": "size = 4\n"}]}
    again = repo.propose("devops-agent/fix-task1", branch, sha, {"terraform/disk.tf": ("size = 4\n", mode)}, "msg", "Bigger disk", "body")
    assert again is pull and len(fake.pulls) == 1


@pytest.mark.parametrize("branch", ["main", "refs/heads/main", "devops-agent/fix-", "devops-agent/fix-a/../../main", "feature/x"])
def test_only_fix_branches_are_ever_written(branch):
    fake = FakeGitHub()
    with pytest.raises(gh.GitHubError, match="refusing"):
        gh.Repo("acme-ab/orders-service", "t", fake).propose(branch, "main", "c0", {}, "m", "t", "b")
    assert not [c for c in fake.calls if c[0] != "GET"]


def test_app_credentials_ask_for_a_token_limited_to_the_repository(monkeypatch):
    monkeypatch.setattr(gh, "app_jwt", lambda app_id, pem: "jwt")
    calls = []

    def call(method, url, token, body=None):
        calls.append((method, url, token, body))
        return {"id": 99} if url.endswith("/installation") else {"token": "inst-token"}
    repo = gh.Repo.connect("acme-ab/orders-service", {"app_id": "1", "private_key": "pem"}, call)
    assert repo.token == "inst-token"
    assert calls[1] == ("POST", "https://api.github.com/app/installations/99/access_tokens", "jwt", {
        "repositories": ["orders-service"], "permissions": {"contents": "write", "pull_requests": "write"}})


def test_auto_merge_is_turned_on_and_off():
    sent = []

    def call(method, url, token, body=None):
        if method == "GET":
            return {}
        sent.append((url, body))
        return {"errors": [{"message": "no"}]} if len(sent) == 3 else {}
    repo, pull = gh.Repo("acme-ab/orders-service", "t", call), {"node_id": "PR_1", "number": 7, "html_url": "https://github.com/x"}
    assert repo.auto_merge(pull) and repo.stop_auto_merge(pull) and not repo.stop_auto_merge(pull)
    assert [("enablePull" in b["query"], "disablePull" in b["query"], b["variables"]) for _, b in sent[:2]] == [
        (True, False, {"id": "PR_1"}), (False, True, {"id": "PR_1"})]


@pytest.mark.parametrize("answer,refused", [("no", True), ("RATE_LIMITED", False), (429, False), (403, False)])
@pytest.mark.parametrize("still", [None, {"merge_method": "squash"}])
def test_auto_merge_that_is_off_already_counts_as_stopped(answer, refused, still):
    def call(method, url, token, body=None):
        if method == "GET":
            return {"auto_merge": still}
        if isinstance(answer, int):
            raise gh.GitHubError("GitHub said no", answer)
        return {"errors": [{"type": answer, "message": "no"}]}
    repo = gh.Repo("acme-ab/orders-service", "t", call)
    assert repo.stop_auto_merge({"node_id": "PR_1", "number": 7}) is (still is None) and repo.refused is refused


def test_a_missing_file_reads_as_none():
    assert gh.Repo("acme-ab/orders-service", "t", FakeGitHub()).read("nope.tf", "c0") is None


def test_repository_names_are_checked():
    with pytest.raises(gh.GitHubError):
        gh.Repo("acme-ab/../other", "t", FakeGitHub())


@pytest.mark.parametrize("secret", [{"token": "t"}, {"app_id": "1", "private_key": "pem"}])
def test_a_connection_that_may_only_read_sends_no_change(monkeypatch, secret):
    monkeypatch.setattr(gh, "app_jwt", lambda app_id, pem: "jwt")
    fake, asked = FakeGitHub(), []

    def call(method, url, token, body=None):
        if token == "jwt":
            asked.append(body)
            return {"id": 99, "token": "t"}
        if (method, url[-8:]) == ("GET", "/pulls/7"):
            return {"auto_merge": None}
        return fake(method, url, token, body)
    repo = gh.Repo.connect("acme-ab/orders-service", secret, call, read_only=True)
    assert asked == ([] if "token" in secret else [None, {"repositories": ["orders-service"], "permissions": {"contents": "read"}}])
    assert repo.read("terraform/disk.tf", "c0") == ("size = 2\n", "100644")
    for method in ("POST", "PATCH", "PUT", "DELETE"):
        with pytest.raises(gh.GitHubError, match="this key may only read"):
            repo.api(method, "/git/refs", {})
    with pytest.raises(gh.GitHubError, match="this key may only read"):
        repo.propose("devops-agent/fix-a", "main", "c0", {"a.tf": ("x", "100644")}, "m", "t", "b")
    assert not repo.auto_merge({"node_id": "PR_1", "number": 7})  # GraphQL is a POST too
    assert {c[0] for c in fake.calls} == {"GET"}


def test_paths_are_the_files_without_links_and_submodules():
    def call(method, url, token, body=None):
        assert (method, url) == ("GET", "https://api.github.com/repos/acme-ab/orders-service/git/trees/c0?recursive=1")
        return {"truncated": True, "tree": [
            {"path": "a", "mode": "040000"}, {"path": "a/b.tf", "mode": "100644"}, {"path": "a/run", "mode": "100755"},
            {"path": "a/link", "mode": "120000"}, {"path": "vendor", "mode": "160000"}]}
    assert gh.Repo("acme-ab/orders-service", "t", call).paths("c0") == (["a/b.tf", "a/run"], True)


@pytest.mark.parametrize("settings,method", [
    ({"allow_squash_merge": True, "allow_merge_commit": True, "allow_rebase_merge": True}, "SQUASH"),
    ({"allow_squash_merge": False, "allow_merge_commit": True, "allow_rebase_merge": True}, "MERGE"),
    ({"allow_squash_merge": False, "allow_merge_commit": False, "allow_rebase_merge": True}, "REBASE"),
    ({}, "SQUASH"),  # GitHub does not say
    (gh.GitHubError("GitHub answered 502", 502), "SQUASH"),
])
def test_auto_merge_uses_a_way_of_merging_the_repository_allows(settings, method):
    sent = []

    def call(verb, url, token, body=None):
        if verb == "GET":
            assert url.endswith("/repos/acme-ab/orders-service")
            if isinstance(settings, Exception):
                raise settings
            return settings
        sent.append(body["query"])
        return {}
    assert gh.Repo("acme-ab/orders-service", "t", call).auto_merge({"node_id": "PR_1", "number": 7}) is True
    assert len(sent) == 1 and f"mergeMethod: {method}}}" in sent[0]


@pytest.mark.parametrize("rule,on,methods", [
    ("MERGE", True, ["SQUASH", "MERGE"]),  # the branch rule allows only merge commits
    ("none", False, ["SQUASH", "MERGE", "REBASE"]),
    ("busy", False, ["SQUASH"]),  # GitHub refused nothing, it was only too busy
])
def test_auto_merge_tries_the_next_way_when_the_branch_rule_refuses_one(rule, on, methods):
    sent = []

    def call(verb, url, token, body=None):
        if verb == "GET":
            return {"allow_squash_merge": True, "allow_merge_commit": True, "allow_rebase_merge": True}
        sent.append(body["query"].split("mergeMethod: ")[1].split("}")[0])
        return {} if sent[-1] == rule else {"errors": [{"message": "no", "type": "RATE_LIMITED" if rule == "busy" else "UNPROCESSABLE"}]}
    repo = gh.Repo("acme-ab/orders-service", "t", call)
    assert repo.auto_merge({"node_id": "PR_1", "number": 7}) is on
    assert sent == methods and repo.refused == (rule == "none")
