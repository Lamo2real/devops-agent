"""Crew room: API, apply logic, chat and sign-in checks, against in-memory fakes."""

import base64
import json
import time

import pytest

import crew_dev
from devops_agent_lambdas.crew import app, auth, github
from devops_agent_lambdas.crew.agents import GITHUB_NOT_CONNECTED, REVIEW


@pytest.fixture()
def d():
    auth._CACHE.clear()
    app._USAGE.clear()
    deps = crew_dev.wire()
    yield deps
    app._DEPS.clear()


def call(method, path, body=None, token="valid", query=None):
    headers = {}
    if token == "valid":
        headers["authorization"] = f"Bearer {crew_dev.dev_token()}"
    elif token:
        headers["authorization"] = f"Bearer {token}"
    event = {"rawPath": path, "requestContext": {"http": {"method": method}}, "headers": headers,
             "body": json.dumps(body) if body is not None else None, "queryStringParameters": query}
    res = app.handler(event)
    data = res["body"]
    if res.get("isBase64Encoded"):
        data = base64.b64decode(data).decode()
        return res["statusCode"], data, res["headers"]
    return res["statusCode"], json.loads(data), res["headers"]


def recruit(name="Pixel", repos=("devops-agent-demo-app",)):
    for repo in repos:
        assert call("POST", "/api/repos", {"name": repo})[0] == 201
    status, agent, _ = call("POST", "/api/agents", {"name": name})
    assert status == 201
    return agent


def token_with(**claims):
    base = {"iss": "https://cognito-idp.eu-north-1.amazonaws.com/eu-north-1_dev", "client_id": "devclient",
            "token_use": "access", "exp": time.time() + 600}
    base.update(claims)
    return "e30." + base64.urlsafe_b64encode(json.dumps(base).encode()).decode().rstrip("=") + ".sig"


# --- sign-in -------------------------------------------------------------------------

def test_api_needs_a_token(d):
    assert call("GET", "/api/board", token=None)[0] == 401


@pytest.mark.parametrize("claims", [
    {"iss": "https://cognito-idp.eu-north-1.amazonaws.com/eu-north-1_attacker"},
    {"client_id": "otherclient"},
    {"token_use": "id"},
    {"exp": time.time() - 5},
])
def test_tokens_from_elsewhere_are_refused(d, claims):
    assert call("GET", "/api/board", token=token_with(**claims))[0] == 401


def b64json(value):
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


@pytest.mark.parametrize("token", [
    "e30." + b64json([1, 2]) + ".sig",           # claims that are not an object
    "e30." + b64json("text") + ".sig",
    b64json([]) + "." + b64json({}) + ".sig",    # header that is not an object
    "not-a-token",
])
def test_malformed_tokens_are_refused_not_crashed(d, token):
    assert call("GET", "/api/board", token=token)[0] == 401


@pytest.mark.parametrize("exp", ["soon", None, True, [1]])
def test_tokens_with_a_strange_expiry_are_refused(d, exp):
    assert call("GET", "/api/board", token=token_with(exp=exp))[0] == 401


def test_sign_in_check_that_breaks_is_a_503(d, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("cannot reach Cognito")
    monkeypatch.setattr(auth, "verify", broken)
    status, body, _ = call("GET", "/api/board", token=token_with())
    assert status == 503 and "try again" in body["error"]


def test_token_rejected_by_cognito_is_refused(d):
    def reject(token):
        raise RuntimeError("NotAuthorizedException")
    d["get_user"] = reject
    assert call("GET", "/api/board", token=token_with())[0] == 401


def test_confirmed_token_is_cached(d):
    seen = []
    d["get_user"] = lambda token: seen.append(token) or {"Username": "u", "UserAttributes": []}
    token = token_with()
    assert call("GET", "/api/board", token=token)[0] == 200
    assert call("GET", "/api/board", token=token)[0] == 200
    assert len(seen) == 1


def test_config_and_page_are_public_with_security_headers(d):
    status, body, headers = call("GET", "/api/config", token=None)
    assert status == 200 and body["clientId"] == "devclient"
    status, html, headers = call("GET", "/", token=None)
    assert status == 200 and "Crew Room" in html
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert "https://cognito-idp.eu-north-1.amazonaws.com" in headers["Content-Security-Policy"]


def test_qr_code_script_is_served_as_a_module(d):
    status, js, headers = call("GET", "/qr.js", token=None)
    assert status == 200 and "export function qrSvg" in js
    assert headers["Content-Type"].startswith("text/javascript")
    status, app, _ = call("GET", "/app.js", token=None)
    assert 'import { qrSvg } from "./qr.js"' in app


def test_effects_script_is_served_as_a_module(d):
    status, js, headers = call("GET", "/fx.js", token=None)
    assert status == 200 and "export function confetti" in js and "export async function pixelWipe" in js
    assert headers["Content-Type"].startswith("text/javascript")
    status, app, _ = call("GET", "/app.js", token=None)
    assert 'import * as fx from "./fx.js"' in app


def test_fonts_are_served_by_the_app_itself(d):
    for name in ("inter-latin", "silkscreen-400-latin", "silkscreen-700-latin"):
        page = app.static(f"/fonts/{name}.woff2")
        assert page["headers"]["Content-Type"].startswith("font/")
        assert base64.b64decode(page["body"])[:4] == b"wOF2"


def test_the_app_icon_and_install_manifest_are_served(d):
    import json

    manifest = app.static("/manifest.webmanifest")
    assert manifest["headers"]["Content-Type"] == "application/manifest+json"
    data = json.loads(base64.b64decode(manifest["body"]))
    assert data["display"] == "standalone" and {"any", "maskable"} == {i["purpose"] for i in data["icons"]}
    for icon in data["icons"]:
        page = app.static(icon["src"])
        assert page["headers"]["Content-Type"] == "image/png"
        assert base64.b64decode(page["body"])[:8] == b"\x89PNG\r\n\x1a\n"
    assert app.static("/icons/logo.svg")["headers"]["Content-Type"] == "image/svg+xml"
    status, html, _ = call("GET", "/", token=None)
    for href in ("/icons/logo.svg", "/icons/apple-touch-icon.png", "/manifest.webmanifest"):
        assert f'href="{href}"' in html


def test_the_page_loads_nothing_from_another_host(d):
    import re

    status, html, headers = call("GET", "/", token=None)
    csp = headers["Content-Security-Policy"]
    assert "style-src 'self';" in csp and "font-src 'self';" in csp
    assert not re.findall(r"https?://", csp.replace(f"https://cognito-idp.{app.os.environ.get('AWS_REGION', 'eu-north-1')}.amazonaws.com", ""))
    _, css, _ = call("GET", "/styles.css", token=None)
    assert not re.findall(r"""(?:src|href)=["']https?://""", html) and "url(http" not in css


def test_every_script_module_is_served_and_its_imports_exist(d):
    import re
    from pathlib import Path

    web = Path(app.__file__).parent / "web"
    modules = sorted(p.name for p in web.glob("*.js"))
    assert {"app.js", "auth.js", "copy.js", "dom.js", "fx.js", "markdown.js", "qr.js", "sprite.js"} <= set(modules)
    for name in modules:
        status, js, headers = call("GET", f"/{name}", token=None)
        assert status == 200 and headers["Content-Type"].startswith("text/javascript"), name
        for target in re.findall(r'from "\./([a-z-]+\.js)"', js) + re.findall(r'import \* as \w+ from "\./([a-z-]+\.js)"', js):
            assert target in modules, f"{name} imports missing {target}"


def test_the_pointer_is_always_the_default_arrow(d):
    """One pointer everywhere, by design: no other cursor value in the app's CSS, scripts or HTML."""
    import re
    from pathlib import Path

    web = Path(app.__file__).parent / "web"
    seen = {}
    for path in [*web.glob("*.css"), *web.glob("*.js"), *web.glob("*.html")]:
        text = path.read_text()
        for value in re.findall(r"cursor\s*:\s*([^;}\s'\"]+)", text):
            seen.setdefault(path.name, set()).add(value.lower())
        assert not re.search(r"\.style\.cursor|setProperty\(\s*['\"]cursor", text), f"{path.name} sets a cursor from script"
        assert "cursor: url" not in text and "cursor:url" not in text
    assert all(values == {"default"} for values in seen.values()), seen
    assert "*, *::before, *::after { box-sizing: border-box; cursor: default; }" in (web / "styles.css").read_text()


def test_static_files_cannot_escape_the_web_folder(d):
    status, html, _ = call("GET", "/../agents.py", token=None)
    assert status == 200 and "<!doctype html>" in html.lower()


# --- board ---------------------------------------------------------------------------------

def test_import_lists_and_rejects_unknown_repos(d):
    status, data, _ = call("GET", "/api/github/repos")
    assert status == 200 and {r["name"] for r in data["repos"]} >= {"orders-service"}
    assert call("POST", "/api/repos", {"name": "does-not-exist"})[0] == 400
    status, repo, _ = call("POST", "/api/repos", {"name": "secret-repo", "id": "999"})
    assert status == 201 and repo["private"] and repo["id"] == "999"


def test_recruit_validates_the_loadout(d):
    assert call("POST", "/api/agents", {"name": ""})[0] == 400
    assert call("POST", "/api/agents", {"name": "<script>"})[0] == 400
    agent = recruit()
    assert agent["status"] == "draft"
    assert call("PUT", f"/api/agents/{agent['id']}", {"skills": ["no-such-skill"]})[0] == 400
    assert call("PUT", f"/api/agents/{agent['id']}", {"repos": ["not-imported"]})[0] == 400


# --- apply -----------------------------------------------------------------------------------

def test_deploy_creates_space_skills_and_reviewed_repo(d):
    agent = recruit()
    status, out, _ = call("PUT", f"/api/agents/{agent['id']}", {
        "skills": ["pull-request-review", "repo-maintenance"], "repos": ["devops-agent-demo-app"],
        "orders": "Own the leaderboard API.", "codeReview": True})
    assert status == 200, out
    assert out["status"] == "ready"
    assert out["deployedRepos"] == ["devops-agent-demo-app"]
    assert out["deployedSkills"] == ["pull-request-review", "repo-maintenance"]

    fake = d["devops"]
    assert fake.names()[:3] == ["create_agent_space", "enable_operator_app", "associate_service"]
    space = fake.calls[0][1]
    assert space["tags"]["devops-agent-crew"] == "acme-pilot"
    assert space["name"].startswith("acme-pilot-pixel-")
    monitor = fake.calls[2][1]["configuration"]["aws"]
    assert monitor["accountType"] == "monitor" and monitor["accountId"] == "123456789012"
    orders = [c for n, c in fake.calls if n == "create_asset" and c["assetType"] == "agents_md"][0]
    assert "Own the leaderboard API." in orders["content"]["file"]["body"]["text"]
    skills = [c["metadata"]["name"] for n, c in fake.calls if n == "create_asset" and c["assetType"] == "skill"]
    assert sorted(skills) == ["pull-request-review", "repo-maintenance"]
    repo = [c for n, c in fake.calls if n == "associate_service" and c["serviceId"] == "svc-github"][0]
    assert repo["configuration"]["github"] == {"repoName": "devops-agent-demo-app", "repoId": "1101",
                                               "owner": "acme-ab", "ownerType": "organization"}
    assert repo["capabilities"] == {REVIEW: {"enabled": True}}


def test_redeploy_only_changes_what_changed(d):
    agent = recruit(repos=("devops-agent-demo-app", "orders-service"))
    call("PUT", f"/api/agents/{agent['id']}", {"skills": ["pull-request-review"], "repos": ["devops-agent-demo-app"]})
    fake = d["devops"]
    fake.calls.clear()

    # Same loadout: nothing to do.
    assert call("PUT", f"/api/agents/{agent['id']}", {})[0] == 200
    assert fake.calls == []

    status, out, _ = call("PUT", f"/api/agents/{agent['id']}", {
        "skills": ["repo-maintenance"], "repos": ["orders-service"], "codeReview": False})
    assert status == 200
    names = fake.names()
    assert "create_agent_space" not in names
    assert names.count("delete_asset") == 1 and names.count("disassociate_service") == 1
    added = [c for n, c in fake.calls if n == "associate_service"][0]
    assert added["capabilities"] == {REVIEW: {"enabled": False}}
    assert out["deployedRepos"] == ["orders-service"]

    fake.calls.clear()
    call("PUT", f"/api/agents/{agent['id']}", {"codeReview": True})
    assert fake.names() == ["update_association"]
    assert fake.calls[0][1]["capabilities"] == {REVIEW: {"enabled": True}}


def test_failed_deploy_is_reported_and_resumes_without_duplicates(d):
    agent = recruit()
    d["devops"].fail_on = "create_asset"
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    assert status == 502 and "refused" in body["error"]
    board = call("GET", "/api/board")[1]
    assert board["agents"][0]["status"] == "error"

    d["devops"].fail_on = None
    status, out, _ = call("PUT", f"/api/agents/{agent['id']}", {})
    assert status == 200 and out["status"] == "ready"
    assert d["devops"].names().count("create_agent_space") == 1


def test_repos_need_github_connected(d, monkeypatch):
    monkeypatch.setenv("GITHUB_SERVICE_ID", "")
    agent = recruit()
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    assert status == 409 and body["error"] == GITHUB_NOT_CONNECTED
    assert d["devops"].calls == []
    assert call("GET", "/api/board")[1]["agents"][0]["status"] == "draft"
    assert call("PUT", f"/api/agents/{agent['id']}", {"repos": []})[0] == 200  # agents without a project still start


def test_an_interrupted_deploy_is_shown_as_failed(d):
    agent = recruit()
    d["store"].set_fields("AGENT", agent["id"], {"status": "deploying"})
    d["store"].claim("AGENT", agent["id"], "applying", int(time.time() * 1000), 600000)
    assert call("GET", "/api/board")[1]["agents"][0]["status"] == "deploying"  # still running

    d["store"].release("AGENT", agent["id"], "applying")  # its Lambda stopped mid-way
    shown = call("GET", "/api/board")[1]["agents"][0]
    assert (shown["status"], shown["error"]) == ("error", app.DEPLOY_INTERRUPTED)

    d["store"].set_fields("AGENT", agent["id"], {"applying": int(time.time() * 1000) - app.APPLY_STALE_MS - 1})
    assert call("GET", "/api/board")[1]["agents"][0]["status"] == "error"  # a claim gone stale
    assert call("PUT", f"/api/agents/{agent['id']}", {})[1]["status"] == "ready"


def test_parallel_deploys_of_one_agent_are_refused(d):
    agent = recruit()
    d["store"].claim("AGENT", agent["id"], "applying", int(time.time() * 1000), 600000)
    assert call("PUT", f"/api/agents/{agent['id']}", {})[0] == 409


def test_repo_with_an_agent_cannot_be_removed(d):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    status, body, _ = call("DELETE", "/api/repos/devops-agent-demo-app")
    assert status == 409 and body["error"] == "Pixel still works on devops-agent-demo-app. Move Pixel off this project first."
    assert "delete_agent_space" not in d["devops"].names()


def test_a_repo_taken_by_a_deploy_in_flight_is_not_removed(d):
    agent = recruit(repos=("devops-agent-demo-app", "orders-service"))
    # Its deploy took the lock and has not saved the loadout yet.
    d["store"].take("REPO", "devops-agent-demo-app", "agent", agent["id"])
    d["store"].claim("AGENT", agent["id"], "applying", int(time.time() * 1000), 600000)
    assert call("DELETE", "/api/repos/devops-agent-demo-app")[0] == 409
    assert d["store"].get("REPO", "devops-agent-demo-app")


def test_a_repo_with_a_lock_left_behind_can_be_removed(d):
    recruit()
    d["store"].take("REPO", "devops-agent-demo-app", "agent", "0" * 32)  # no such agent
    assert call("DELETE", "/api/repos/devops-agent-demo-app")[0] == 200
    assert d["store"].get("REPO", "devops-agent-demo-app") is None


# --- one agent per repository ------------------------------------------------------------------

def test_an_agent_works_on_one_repository(d):
    agent = recruit(repos=("devops-agent-demo-app", "orders-service"))
    status, body, _ = call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app", "orders-service"]})
    assert status == 400 and "one repository" in body["error"]
    assert call("POST", "/api/agents", {"name": "Twin", "repos": ["devops-agent-demo-app", "orders-service"]})[0] == 400
    assert d["devops"].calls == []


def test_a_repository_takes_one_agent(d):
    first = recruit("Pixel")
    second = recruit("Bolt")
    assert call("PUT", f"/api/agents/{first['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 200
    d["devops"].calls.clear()

    status, body, _ = call("PUT", f"/api/agents/{second['id']}", {"repos": ["devops-agent-demo-app"]})
    assert status == 409 and "Pixel already works on devops-agent-demo-app" in body["error"]
    assert d["devops"].calls == []  # nothing touched in AWS
    board = call("GET", "/api/board")[1]
    assert {a["name"]: a["repos"] for a in board["agents"]} == {"Pixel": ["devops-agent-demo-app"], "Bolt": []}
    assert call("POST", "/api/agents", {"name": "Echo", "repos": ["devops-agent-demo-app"]})[0] == 409
    assert sorted(a["name"] for a in call("GET", "/api/board")[1]["agents"]) == ["Bolt", "Pixel"]


def test_a_wanted_but_undeployed_repository_is_taken_too(d):
    first = recruit("Pixel")
    second = recruit("Bolt")
    d["devops"].fail_on = "create_agent_space"
    assert call("PUT", f"/api/agents/{first['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 502
    d["devops"].fail_on = None
    assert call("PUT", f"/api/agents/{second['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 409


def test_the_claim_is_atomic(d):
    # Another request took the repository between the check and the write.
    first = recruit("Pixel")
    d["store"].take("REPO", "devops-agent-demo-app", "agent", first["id"])
    d["store"].claim("AGENT", first["id"], "applying", int(time.time() * 1000), 600000)  # its deploy is running
    second = recruit("Bolt")
    status, body, _ = call("PUT", f"/api/agents/{second['id']}", {"repos": ["devops-agent-demo-app"]})
    assert status == 409 and "one agent per repository" in body["error"]


def test_moving_an_agent_frees_its_old_repository(d):
    first = recruit("Pixel", repos=("devops-agent-demo-app", "orders-service"))
    second = recruit("Bolt", repos=())
    call("PUT", f"/api/agents/{first['id']}", {"repos": ["devops-agent-demo-app"]})
    status, out, _ = call("PUT", f"/api/agents/{first['id']}", {"repos": ["orders-service"]})
    assert status == 200 and out["deployedRepos"] == ["orders-service"]
    assert call("PUT", f"/api/agents/{second['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 200
    assert call("PUT", f"/api/agents/{second['id']}", {"repos": ["orders-service"]})[0] == 409


def test_a_repository_still_associated_stays_taken(d):
    first = recruit("Pixel", repos=("devops-agent-demo-app", "orders-service"))
    second = recruit("Bolt", repos=())
    call("PUT", f"/api/agents/{first['id']}", {"repos": ["devops-agent-demo-app"]})
    d["devops"].fail_on = "disassociate_service"  # leaving fails: still on it in AWS
    assert call("PUT", f"/api/agents/{first['id']}", {"repos": ["orders-service"]})[0] == 502
    d["devops"].fail_on = None
    assert call("PUT", f"/api/agents/{second['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 409
    assert call("PUT", f"/api/agents/{first['id']}", {})[0] == 200  # the retry leaves it
    assert call("PUT", f"/api/agents/{second['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 200


def test_unassigning_and_dismissing_free_the_repository(d):
    first = recruit("Pixel")
    second = recruit("Bolt")
    third = recruit("Echo")
    call("PUT", f"/api/agents/{first['id']}", {"repos": ["devops-agent-demo-app"]})
    call("PUT", f"/api/agents/{first['id']}", {"repos": []})
    assert call("PUT", f"/api/agents/{second['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 200
    assert call("DELETE", f"/api/agents/{second['id']}")[0] == 200
    assert call("PUT", f"/api/agents/{third['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 200


def test_reimporting_keeps_the_repositorys_agent(d):
    first = recruit("Pixel")
    call("PUT", f"/api/agents/{first['id']}", {"repos": ["devops-agent-demo-app"]})
    assert call("POST", "/api/repos", {"name": "devops-agent-demo-app"})[0] == 201
    assert d["store"].get("REPO", "devops-agent-demo-app")["agent"] == first["id"]


def test_a_lock_left_by_an_agent_that_moved_on_is_reclaimed(d):
    first = recruit("Pixel", repos=("devops-agent-demo-app", "orders-service"))
    second = recruit("Bolt", repos=())
    call("PUT", f"/api/agents/{first['id']}", {"repos": ["orders-service"]})
    d["store"].take("REPO", "devops-agent-demo-app", "agent", first["id"])  # as if a free() was lost
    assert call("PUT", f"/api/agents/{second['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 200


def test_a_lock_of_an_agent_mid_deploy_is_respected(d):
    first = recruit("Pixel", repos=("devops-agent-demo-app", "orders-service"))
    second = recruit("Bolt", repos=())
    d["store"].take("REPO", "devops-agent-demo-app", "agent", first["id"])
    d["store"].claim("AGENT", first["id"], "applying", int(time.time() * 1000), 600000)
    assert call("PUT", f"/api/agents/{second['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 409


def test_reimport_never_overwrites_the_lock(d):
    first = recruit("Pixel")
    d["store"].set_fields("REPO", "devops-agent-demo-app", {"description": "old"})
    d["store"].take("REPO", "devops-agent-demo-app", "agent", first["id"])
    assert call("POST", "/api/repos", {"name": "devops-agent-demo-app"})[0] == 201
    item = d["store"].get("REPO", "devops-agent-demo-app")
    assert item["agent"] == first["id"] and item["description"] != "old"


def test_a_claim_left_by_a_gone_agent_is_reclaimed(d):
    recruit("Pixel")
    d["store"].take("REPO", "devops-agent-demo-app", "agent", "0" * 32)  # no such agent
    second = recruit("Bolt", repos=())
    assert call("PUT", f"/api/agents/{second['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 200


def test_dismiss_deletes_the_agent_space(d):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    assert call("DELETE", f"/api/agents/{agent['id']}")[0] == 200
    assert "delete_agent_space" in d["devops"].names()
    assert call("GET", "/api/board")[1]["agents"] == []


def test_the_terraform_agent_space_is_never_dismissed(d):
    agent = recruit()
    d["store"].set_fields("AGENT", agent["id"], {"applied": {"agentSpaceId": "space-main"}})
    assert call("DELETE", f"/api/agents/{agent['id']}")[0] == 502
    assert "delete_agent_space" not in d["devops"].names()


# --- chat -------------------------------------------------------------------------------------

def test_talking_needs_a_deployed_agent(d):
    agent = recruit()
    assert call("POST", f"/api/agents/{agent['id']}/messages", {"text": "hi"})[0] == 409


def test_chat_turn_streams_the_answer_without_hidden_reasoning(d):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    status, _, _ = call("POST", f"/api/agents/{agent['id']}/messages", {"text": "Health check please"})
    assert status == 202
    status, data, _ = call("GET", f"/api/agents/{agent['id']}/messages")
    roles = [m["role"] for m in data["messages"]]
    assert roles == ["operator", "agent"]
    answer = data["messages"][1]
    assert answer["done"] and "leaderboard bucket" in answer["text"]
    assert "internal reasoning" not in answer["text"]
    assert answer["text"].count("leaderboard bucket") == 1 and "Repository health check" not in answer["text"]
    assert data["busy"] is False
    sent = [c for n, c in d["devops"].calls if n == "send_message"][0]
    assert sent["content"] == "Health check please"

    # The chat continues in the same execution.
    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "Thanks"})
    assert d["devops"].names().count("create_chat") == 1


def test_failed_chat_turn_is_shown_and_frees_the_agent(d):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    d["devops"].fail_on = "send_message"
    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "hi"})
    data = call("GET", f"/api/agents/{agent['id']}/messages")[1]
    assert data["messages"][-1]["role"] == "system"
    assert data["busy"] is False


def deployed(name="Pixel"):
    agent = recruit(name)
    assert call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 200
    return agent


def messages(agent):
    return call("GET", f"/api/agents/{agent['id']}/messages")[1]


def test_an_expired_conversation_is_replaced_and_the_message_still_answered(d):
    agent = deployed()
    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "one"})
    expired = d["store"].get("AGENT", agent["id"])["chatExecutionId"]
    d["devops"].ended_chats.add(expired)

    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "two"})
    answer = messages(agent)["messages"][-1]
    assert answer["role"] == "agent" and answer["done"] and "leaderboard bucket" in answer["text"]
    sent = [c["executionId"] for n, c in d["devops"].calls if n == "send_message"]
    fresh = d["store"].get("AGENT", agent["id"])["chatExecutionId"]
    assert sent == [expired, expired, fresh] and fresh != expired


def test_a_refused_message_keeps_the_conversation(d):
    agent = deployed()
    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "one"})
    kept = d["store"].get("AGENT", agent["id"])["chatExecutionId"]
    d["devops"].fail_on = "send_message"  # a ValidationException about the message, not the conversation
    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "two"})
    assert d["store"].get("AGENT", agent["id"])["chatExecutionId"] == kept
    assert d["devops"].names().count("create_chat") == 1
    assert messages(agent)["messages"][-1]["role"] == "system"


def test_a_new_conversation_that_fails_is_not_sent_again(d):
    agent = deployed()
    d["devops"].fail_on = "send_message"
    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "hi"})
    assert d["devops"].names().count("send_message") == 1
    assert messages(agent)["messages"][-1]["text"] == "Pixel couldn't be reached. Please try again in a moment."


def test_an_answer_the_agent_gives_up_on_is_shown_plainly(d):
    agent = deployed()
    d["devops"].send_message = lambda **kw: {"events": iter([{"responseFailed": {"errorCode": "InternalError"}}])}
    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "hi"})
    last = messages(agent)["messages"][-1]
    assert (last["role"], last["text"]) == ("system", "Pixel couldn't answer that. Please try again.")


def test_starting_a_new_conversation_clears_the_chat(d):
    agent = deployed()
    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "one"})
    assert call("DELETE", f"/api/agents/{agent['id']}/messages")[0] == 200
    assert messages(agent)["messages"] == []
    assert not d["store"].get("AGENT", agent["id"])["chatExecutionId"]
    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "two"})
    assert d["devops"].names().count("create_chat") == 2


def test_a_new_conversation_waits_for_the_answer_in_progress(d):
    agent = deployed()
    d["store"].claim("AGENT", agent["id"], "chatting", int(time.time() * 1000), app.CHAT_STALE_MS)
    status, body, _ = call("DELETE", f"/api/agents/{agent['id']}/messages")
    assert status == 409 and "still answering" in body["error"]


def put_line(d, agent, at):
    d["store"].put(f"CHAT#{agent['id']}", f"{at:013d}-1", {"role": "agent", "text": "half an", "done": False, "at": at})


def test_an_answer_cut_off_mid_stream_is_shown_as_failed(d):
    agent = deployed()
    put_line(d, agent, int(time.time() * 1000) - 5000)  # its Lambda stopped; chatting was never released
    d["store"].set_fields("AGENT", agent["id"], {"chatting": int(time.time() * 1000) - app.CHAT_STALE_MS - 1})
    data = messages(agent)
    assert data["busy"] is False
    assert [(m["role"], m["text"], m["done"]) for m in data["messages"]] == [("system", app.REPLY_CUT_OFF, True)]


def test_only_the_answer_being_written_now_shows_as_typing(d):
    agent = deployed()
    now = int(time.time() * 1000)
    put_line(d, agent, now - 60000)                    # an earlier turn that died
    d["store"].claim("AGENT", agent["id"], "chatting", now, app.CHAT_STALE_MS)
    put_line(d, agent, now)                            # the turn running now
    data = messages(agent)
    assert data["busy"] is True
    assert [(m["role"], m["done"]) for m in data["messages"]] == [("system", True), ("agent", False)]


def test_agent_ids_are_validated(d):
    # Ids that match the routes but are not agent ids (32 hex characters).
    for path in ("/api/agents/..%2F..%2Fx/messages", "/api/agents/NOTHEX0000000000000000000000000000/messages"):
        status, body, _ = call("GET", path)
        assert (status, body["error"]) == (404, "no such agent")
    assert call("PUT", "/api/agents/notanid", {})[1]["error"] == "no such agent"


def test_chat_poll_returns_lines_from_the_given_key(d):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    call("POST", f"/api/agents/{agent['id']}/messages", {"text": "one"})
    first = call("GET", f"/api/agents/{agent['id']}/messages")[1]["messages"]
    since = call("GET", f"/api/agents/{agent['id']}/messages", query={"after": first[1]["key"]})[1]["messages"]
    assert [m["key"] for m in since] == [first[1]["key"]]


# --- apply edge cases ---------------------------------------------------------------------------

def test_failed_removal_keeps_the_id_and_retries(d):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"skills": ["repo-maintenance"], "repos": ["devops-agent-demo-app"]})
    d["devops"].fail_on = "delete_asset"
    assert call("PUT", f"/api/agents/{agent['id']}", {"skills": []})[0] == 502
    stale = d["store"].get("AGENT", agent["id"])["applied"]["staleAssets"]
    assert len(stale) == 1
    d["devops"].fail_on = None
    assert call("PUT", f"/api/agents/{agent['id']}", {})[0] == 200
    deleted = [c["assetId"] for n, c in d["devops"].calls if n == "delete_asset"]
    assert deleted[-1] == stale[0]
    assert d["store"].get("AGENT", agent["id"])["applied"]["staleAssets"] == []


def test_changed_skill_text_is_uploaded_again(d):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"skills": ["repo-maintenance"], "repos": ["devops-agent-demo-app"]})
    skills = app.available_skills()
    skills["repo-maintenance"]["content"] += "\nNew rule."
    d["skills"] = lambda: skills
    before = d["devops"].names().count("create_asset")
    assert call("PUT", f"/api/agents/{agent['id']}", {})[0] == 200
    assert d["devops"].names().count("create_asset") == before + 1
    assert d["devops"].names()[-1] == "delete_asset"


def test_association_made_before_a_crash_is_reused(d):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    record = d["store"].get("AGENT", agent["id"])
    record["applied"]["repos"] = {}  # as if the save after associate_service never happened
    d["store"].set_fields("AGENT", agent["id"], {"applied": record["applied"]})
    associations = d["devops"].names().count("associate_service")
    assert call("PUT", f"/api/agents/{agent['id']}", {})[0] == 200
    assert d["devops"].names().count("associate_service") == associations
    assert "update_association" in d["devops"].names()


def test_unexpected_error_marks_the_agent_failed_and_frees_it(d):
    agent = recruit()
    def boom(*args, **kwargs):
        raise KeyError("surprise")
    d["devops"].create_agent_space = boom
    assert call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 500
    record = d["store"].get("AGENT", agent["id"])
    assert record["status"] == "error" and not record["applying"]
    shown = call("GET", "/api/board")[1]["agents"][0]
    assert (shown["error"], shown["errorDetail"]) == (app.DEPLOY_BROKE, "KeyError: 'surprise'")  # for Details

    d["devops"].create_agent_space = lambda **kw: (_ for _ in ()).throw(KeyError("again"))
    d["store"].set_fields("AGENT", agent["id"], {"errorDetail": "stale"})
    call("PUT", f"/api/agents/{agent['id']}", {})
    assert call("GET", "/api/board")[1]["agents"][0]["errorDetail"] == "KeyError: 'again'"  # never an older one


def test_operator_app_validation_error_is_retried_later(d):
    agent = recruit()
    d["devops"].fail_on = "enable_operator_app"
    assert call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})[0] == 200
    assert not d["store"].get("AGENT", agent["id"])["applied"].get("operatorApp")
    d["devops"].fail_on = None
    call("PUT", f"/api/agents/{agent['id']}", {})
    assert d["store"].get("AGENT", agent["id"])["applied"]["operatorApp"] is True


# --- token signatures ---------------------------------------------------------------------------

def _prime(bits, rng):
    while True:
        n = rng.getrandbits(bits) | (1 << bits - 1) | 1
        if all(pow(a, n - 1, n) == 1 for a in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)):
            return n


def _rsa_key():
    import random
    rng = random.Random(7)
    e = 65537
    while True:
        p, q = _prime(1024, rng), _prime(1024, rng)
        phi = (p - 1) * (q - 1)
        if p != q and phi % e:
            return p * q, e, pow(e, -1, phi)


def _sign(n, dkey, header, claims):
    import hashlib
    enc = lambda obj: base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    signed = f"{enc(header)}.{enc(claims)}"
    size = (n.bit_length() + 7) // 8
    digest = auth.SHA256_PREFIX + hashlib.sha256(signed.encode()).digest()
    block = b"\x00\x01" + b"\xff" * (size - 3 - len(digest)) + b"\x00" + digest
    sig = pow(int.from_bytes(block, "big"), dkey, n).to_bytes(size, "big")
    return signed + "." + base64.urlsafe_b64encode(sig).decode().rstrip("=")


def test_only_tokens_signed_by_the_pool_pass(d):
    n, e, dkey = _rsa_key()
    b64 = lambda i: base64.urlsafe_b64encode(i.to_bytes((i.bit_length() + 7) // 8, "big")).decode().rstrip("=")
    fetched = []
    jwks = {"keys": [{"kid": "k1", "kty": "RSA", "alg": "RS256", "n": b64(n), "e": b64(e)}]}
    auth._JWKS.update(keys={}, at=0.0)
    d["check_signature"] = auth.jwks_signature_check(lambda issuer: fetched.append(issuer) or jwks)
    claims = {"iss": "https://cognito-idp.eu-north-1.amazonaws.com/eu-north-1_dev", "client_id": "devclient",
              "token_use": "access", "exp": time.time() + 600}
    good = _sign(n, dkey, {"alg": "RS256", "kid": "k1"}, claims)
    assert call("GET", "/api/board", token=good)[0] == 200
    head, body, sig = good.split(".")
    tampered = _sign(n, dkey, {"alg": "RS256", "kid": "k1"}, {**claims, "exp": claims["exp"] + 1}).split(".")[1]
    assert call("GET", "/api/board", token=f"{head}.{tampered}.{sig}")[0] == 401
    assert call("GET", "/api/board", token=f"{head}.{body}.{sig[:-4]}AAAA")[0] == 401
    none_alg = base64.urlsafe_b64encode(json.dumps({"alg": "none", "kid": "k1"}).encode()).decode().rstrip("=")
    assert call("GET", "/api/board", token=f"{none_alg}.{body}.")[0] == 401
    assert fetched == [claims["iss"]]  # keys fetched once
    auth._JWKS.update(keys={}, at=0.0)


def test_unverified_email_is_not_an_identity(d):
    d["get_user"] = lambda token: {"Username": "sub-123", "UserAttributes": [
        {"Name": "email", "Value": "boss@example.com"}, {"Name": "email_verified", "Value": "false"}]}
    agent = recruit()
    assert d["store"].get("AGENT", agent["id"])["createdBy"] == "sub-123"


# --- owner in Slack, per repository (step 2) -----------------------------------------------

def test_owner_channel_is_checked_and_saved(d):
    recruit()
    path = "/api/repos/devops-agent-demo-app/owner"
    assert call("PUT", path, {"slackChannel": "#ops"})[0] == 400
    assert call("PUT", path, {"slackChannel": "C0123ABCD9", "slackMention": "bob"})[0] == 400
    assert call("PUT", path, {"slackMention": "U0456EFGH7"})[0] == 400  # a person needs a channel
    status, repo, _ = call("PUT", path, {"slackChannel": "c0123abcd9", "slackMention": "u0456efgh7"})
    assert status == 200 and repo["slackChannel"] == "C0123ABCD9" and repo["slackMention"] == "U0456EFGH7"
    assert d["devops"].slack_channels == ["C0123ABCD9"]
    board = call("GET", "/api/board")[1]
    assert board["slack"]["connected"] and board["repos"][0]["slackChannel"] == "C0123ABCD9"
    assert call("PUT", "/api/repos/nope/owner", {"slackChannel": "C0123ABCD9"})[0] == 404


def test_owner_setup_failure_is_explained(d):
    from devops_agent_lambdas import slack as slack_mod
    recruit()

    def refuse(channel):
        raise slack_mod.SlackSetupError("Slack is not connected yet: set SLACK_TEAM_ID")
    d["slack_setup"] = refuse
    status, body, _ = call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0123ABCD9"})
    assert status == 409 and "SLACK_TEAM_ID" in body["error"]
    assert not d["store"].get("REPO", "devops-agent-demo-app").get("slackChannel")


def test_test_message_goes_to_the_owner_channel(d):
    recruit()
    assert call("POST", "/api/repos/devops-agent-demo-app/owner/test")[0] == 409  # no owner yet
    call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0123ABCD9", "slackMention": "U0456EFGH7"})
    assert call("POST", "/api/repos/devops-agent-demo-app/owner/test")[0] == 200
    channel, body = d["devops"].slack_messages[0]
    assert channel == "C0123ABCD9" and "test message" in body["content"]["description"]


def test_owner_can_be_removed_and_survives_reimport(d):
    recruit()
    call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0123ABCD9"})
    call("POST", "/api/repos", {"name": "devops-agent-demo-app"})
    assert d["store"].get("REPO", "devops-agent-demo-app")["slackChannel"] == "C0123ABCD9"
    status, repo, _ = call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": ""})
    assert status == 200 and repo["slackChannel"] == ""


def test_agent_posts_its_findings_in_its_repos_owner_channel(d):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    fake = d["devops"]
    fake.calls.clear()
    call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0123ABCD9"})
    linked = [c for n, c in fake.calls if n == "associate_service" and c["serviceId"] == "svc-slack"]
    assert linked and linked[0]["configuration"]["slack"] == {
        "workspaceId": "T0DEVTEAM1", "workspaceName": "Acme",
        "transmissionTarget": {"opsOncallTarget": {"channelId": "C0123ABCD9"}}}

    fake.calls.clear()  # a new channel moves the same link
    call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0999ZZZZ9"})
    moved = [c for n, c in fake.calls if n == "update_association"]
    assert moved and moved[0]["configuration"]["slack"]["transmissionTarget"]["opsOncallTarget"]["channelId"] == "C0999ZZZZ9"
    assert "associate_service" not in fake.names()

    fake.calls.clear()  # no owner: the link goes
    call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": ""})
    assert "disassociate_service" in fake.names()
    assert "slack" not in d["store"].get("AGENT", agent["id"])["applied"]


def test_without_slack_in_devops_agent_the_owner_still_gets_plain_messages(d):
    d["devops"].slack_registered = False
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    status, repo, _ = call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0123ABCD9"})
    assert status == 200 and not [c for n, c in d["devops"].calls if n == "associate_service" and c["serviceId"] == "svc-slack"]
    assert repo["agentSlack"] == "unavailable"  # the agent itself cannot post there
    assert call("GET", "/api/board")[1]["agents"][0]["slackChannel"] == ""


def test_the_board_says_where_the_agent_itself_posts(d):
    agent = recruit()
    path = "/api/repos/devops-agent-demo-app/owner"
    assert call("PUT", path, {"slackChannel": "C0123ABCD9"})[1]["agentSlack"] == "none"  # not started yet
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    status, repo, _ = call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0123ABCD9"})
    assert status == 200 and repo["agentSlack"] == "linked"
    assert call("GET", "/api/board")[1]["agents"][0]["slackChannel"] == "C0123ABCD9"
    status, repo, _ = call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": ""})
    assert repo["agentSlack"] == "linked" and call("GET", "/api/board")[1]["agents"][0]["slackChannel"] == ""

    d["store"].claim("AGENT", agent["id"], "applying", int(time.time() * 1000), app.APPLY_STALE_MS)
    assert call("PUT", path, {"slackChannel": "C0123ABCD9"})[1]["agentSlack"] == "later"  # being deployed


def test_a_slack_problem_never_fails_the_agents_deploy(d):
    from botocore.exceptions import ClientError
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    fake = d["devops"]
    real = fake.associate_service

    def refuse_slack(**kw):
        if kw.get("serviceId") == "svc-slack":
            raise ClientError({"Error": {"Code": "ValidationException", "Message": "channel not found"}}, "AssociateService")
        return real(**kw)
    fake.associate_service = refuse_slack
    status, repo, _ = call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0123ABCD9"})
    assert status == 200 and repo["agentSlack"] == "failed"
    saved = d["store"].get("AGENT", agent["id"])
    assert saved["status"] == "ready" and "slack" not in saved["applied"]


def test_moving_the_slack_link_leaves_the_rest_of_the_deploy_alone(d, monkeypatch):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    monkeypatch.setitem(d["crew"].env, "GITHUB_SERVICE_ID", "")  # a full deploy would now fail
    d["devops"].calls.clear()
    status, repo, _ = call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0123ABCD9"})
    assert status == 200 and repo["agentSlack"] == "linked"
    assert d["store"].get("AGENT", agent["id"])["status"] == "ready"
    assert set(d["devops"].names()) <= {"list_services", "list_associations", "associate_service"}


def test_slack_registered_later_is_found_without_a_restart(d):
    d["devops"].slack_registered = False
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0123ABCD9"})
    d["devops"].slack_registered = True
    call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0999ZZZZ9"})
    assert d["store"].get("AGENT", agent["id"])["applied"]["slack"]["channel"] == "C0999ZZZZ9"


def test_slack_link_removed_outside_the_app_is_made_again(d):
    from botocore.exceptions import ClientError
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"repos": ["devops-agent-demo-app"]})
    call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0123ABCD9"})
    fake = d["devops"]

    def gone(**kw):
        raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "no such association"}}, "UpdateAssociation")
    fake.update_association = gone
    fake.calls.clear()
    call("PUT", "/api/repos/devops-agent-demo-app/owner", {"slackChannel": "C0999ZZZZ9"})
    assert [c for n, c in fake.calls if n == "associate_service" and c["serviceId"] == "svc-slack"]
    assert d["store"].get("AGENT", agent["id"])["applied"]["slack"]["channel"] == "C0999ZZZZ9"


# --- usage and GitHub listing -------------------------------------------------------------------

def test_usage_shows_every_billed_kind_and_a_failure_is_retried_soon(d):
    clock = [1000.0]
    d["now_ms"] = lambda: int(clock[0] * 1000)
    working = d["devops"].get_account_usage

    def down(**kw):
        raise ConnectionError("usage service down")
    d["devops"].get_account_usage = down
    assert app.usage() is None
    d["devops"].get_account_usage = working
    clock[0] += app.USAGE_RETRY - 1
    assert app.usage() is None  # not asked again at once
    clock[0] += 2
    assert set(app.usage()) == {*app.USAGE_KEYS, "periodEnd"}
    d["devops"].get_account_usage = down
    clock[0] += app.USAGE_TTL - 1
    assert app.usage()["monthlyAccountOnDemandHours"] == {"used": 3.4, "limit": 20}  # a good answer is kept
    assert app.usage()["periodEnd"] == "2027-01-01T00:00:00+00:00"  # the HUD says when the hours reset


def test_every_page_of_public_repositories_is_listed():
    repos = [{"name": f"repo-{i}", "id": i, "archived": i == 7} for i in range(250)]
    asked = []

    def get(url):
        asked.append(url)
        page = int(url.rsplit("page=", 1)[1])
        return repos[(page - 1) * github.PAGE_SIZE:page * github.PAGE_SIZE]

    found = github.list_repos("acme-ab", "organization", get)
    assert len(asked) == 3 and asked[0].startswith("https://api.github.com/orgs/acme-ab/repos?")
    assert len(found) == 249 and "repo-7" not in {r["name"] for r in found}


def test_listing_stops_after_the_last_page_allowed():
    asked = []

    def get(url):
        asked.append(url)
        return [{"name": "r", "id": 1}] * github.PAGE_SIZE
    assert len(github.list_repos("acme-ab", "user", get)) == github.PAGE_SIZE * github.MAX_PAGES
    assert len(asked) == github.MAX_PAGES
