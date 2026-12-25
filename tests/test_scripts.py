"""scripts/destroy.sh, github_setup.sh and bootstrap.sh, run for real against
stub aws, terraform and gh commands that record every call."""

import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REPO = "acme-ab/devops-agent"  # DEPLOY_GITHUB_REPOSITORY in project.env.example

STUB = f"""#!{sys.executable}
import json, os, sys
command = [os.path.basename(sys.argv[0]), *sys.argv[1:]]
line = " ".join(command)
# Like gh: only `--input -` and `variable set` or `secret set` without --body read stdin.
reads_stdin = "--input" in command or (command[1:3] in (["variable", "set"], ["secret", "set"]) and "--body" not in command)
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps({{"command": line, "stdin": sys.stdin.read() if reads_stdin else ""}}) + "\\n")
with open(os.environ["STUB_RESPONSES"]) as f:
    for needle, out, code, *err in json.load(f):
        if needle in line:
            sys.stdout.write(out)
            sys.stderr.write("".join(err))
            sys.exit(code)
"""


@pytest.fixture(scope="session")
def stub_bin(tmp_path_factory) -> Path:
    """Stub aws, terraform and gh, made once (new executables are slow to start the first time)."""
    bin_dir = tmp_path_factory.mktemp("bin")
    for name in ("aws", "terraform", "gh"):
        (bin_dir / name).write_text(STUB)
        (bin_dir / name).chmod(0o755)
    return bin_dir


class Scripts:
    """A copy of the scripts with project.env, and the stub commands' call log."""

    def __init__(self, tmp_path: Path, stub_bin: Path, settings: dict[str, str] | None = None):
        self.root = tmp_path / "repo"
        shutil.copytree(ROOT / "scripts", self.root / "scripts")
        (self.root / "build" / "lambda").mkdir(parents=True)
        (self.root / "terraform" / "bootstrap").mkdir(parents=True)
        env = (ROOT / "project.env.example").read_text()
        for key, value in (settings or {}).items():
            env = re.sub(rf"(?m)^{key}=.*$", f"{key}={value}", env)
        (self.root / "project.env").write_text(env)
        self.bin = stub_bin
        self.log = tmp_path / "calls.jsonl"
        self.responses = tmp_path / "responses.json"
        self.respond([])

    def respond(self, rules: list[tuple[str, str, int]]) -> None:
        """First rule whose text appears in the command wins: (text, stdout, exit code), and stderr if there is any."""
        self.responses.write_text(json.dumps([("sts get-caller-identity", "123456789012\n", 0), *rules,
                                              ("customization/sub", f"repo:{REPO}\n", 0)]))

    def run(self, script: str, answer: str = "", **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(self.root / "scripts" / script)],
            capture_output=True, text=True, input=answer,
            env={"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.root), "PYTHON": sys.executable,
                 "STUB_LOG": str(self.log), "STUB_RESPONSES": str(self.responses), **env},
        )

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def commands(self, *needles: str) -> list[str]:
        return [c["command"] for c in self.calls() if all(n in c["command"] for n in needles)]

    def config(self, key: str) -> str:
        return subprocess.run([sys.executable, str(self.root / "scripts" / "config.py"), "--env-file",
                               str(self.root / "project.env"), "get", key],
                              capture_output=True, text=True, check=True).stdout.strip()


# --- destroy.sh ----------------------------------------------------------------------


@pytest.fixture
def destroy(tmp_path, stub_bin):
    return Scripts(tmp_path, stub_bin, {"CREW_ENABLED": "true", "CREW_ADMIN_EMAILS": "ops@example.com"})


def test_destroy_deletes_only_this_projects_crew_agents_before_the_stack(destroy):
    prefix = destroy.config("NAME_PREFIX")
    destroy.respond([
        ("list-agent-spaces", "s1\ts2\ts3\n", 0),
        ("agentspace/s1", f"{prefix}\n", 0),
        ("agentspace/s2", "another-project\n", 0),
        ("agentspace/s3", "None\n", 0),
    ])
    run = destroy.run("destroy.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    assert destroy.commands("delete-agent-space") == [
        "aws devops-agent delete-agent-space --region eu-north-1 --agent-space-id s1"
    ]
    order = [c["command"] for c in destroy.calls()]
    apply = next(i for i, c in enumerate(order) if c.startswith("terraform") and " apply " in c)
    assert order.index(destroy.commands("delete-agent-space")[0]) < apply
    assert "the crew room's 1 agent(s) are deleted too: s1" in run.stderr


def test_destroy_stops_when_it_cannot_list_agents_and_the_crew_room_is_on(destroy):
    destroy.respond([("list-agent-spaces", "", 254)])
    run = destroy.run("destroy.sh", AUTO_APPROVE="1")
    assert run.returncode != 0
    assert "the crew's agents would be left behind" in run.stderr
    assert not destroy.commands("terraform", "plan") and not destroy.commands("terraform", "apply")


def test_destroy_stops_when_it_cannot_list_slack_channels_and_the_crew_room_is_on(destroy):
    """A Slack workspace chosen in the crew room is not in project.env, so SLACK_TEAM_ID says nothing."""
    assert destroy.config("SLACK_TEAM_ID") == ""
    for call in ("describe-slack-channel-configurations", "sns list-topics"):
        destroy.respond([(call, "", 254)])
        run = destroy.run("destroy.sh", AUTO_APPROVE="1")
        assert run.returncode != 0 and "Slack channels would be left behind" in run.stderr
    assert not destroy.commands("terraform", " apply ")


def test_destroy_names_the_accounts_that_stay_connected(destroy):
    prefix = destroy.config("NAME_PREFIX")
    destroy.respond([("dynamodb query", "210987654321\t333333333333\n", 0)])
    run = destroy.run("destroy.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    assert f"deletes the CloudFormation stack {prefix}-crew-account there: 210987654321 333333333333" in run.stderr
    destroy.respond([("dynamodb query", "", 254)])
    run = destroy.run("destroy.sh", AUTO_APPROVE="1")
    assert run.returncode == 0 and "cannot see which other AWS accounts are connected" in run.stderr


def test_destroy_goes_on_without_the_list_when_the_crew_room_is_off(tmp_path, stub_bin):
    scripts = Scripts(tmp_path, stub_bin)
    scripts.respond([("list-agent-spaces", "", 254)])
    run = scripts.run("destroy.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    assert "skipping the crew room check" in run.stderr
    assert scripts.commands("terraform", "apply") and not scripts.commands("delete-agent-space")


def test_destroy_deletes_the_crew_rooms_own_secrets(destroy):
    prefix = destroy.config("NAME_PREFIX")
    destroy.respond([
        ("list-agent-spaces", "", 0),
        ("list-secrets", f"{prefix}-crew-webhook-a1\t{prefix}\n{prefix}-crew-github-webhook\t{prefix}\n"
                         f"{prefix}-crew-copied\tNone\n{prefix}-crew-teams-0123456789abcdef\t{prefix}\n"
                         f"{prefix}-crew-servicenow\t{prefix}\n{prefix}-crew-jira\t{prefix}\n{prefix}-crew-x\t{prefix}-crew\n", 0),
    ])
    run = destroy.run("destroy.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    (listed,) = destroy.commands("list-secrets")
    assert f"--filters Key=name,Values={prefix}-crew- " in listed
    assert destroy.commands("delete-secret") == [
        f"aws secretsmanager delete-secret --region eu-north-1 --secret-id {prefix}-crew-{name} --force-delete-without-recovery"
        for name in ("webhook-a1", "github-webhook", "teams-0123456789abcdef", "servicenow", "jira")
    ]
    order = [c["command"] for c in destroy.calls()]
    apply = next(i for i, c in enumerate(order) if c.startswith("terraform") and " apply " in c)
    assert order.index(destroy.commands("delete-secret")[-1]) < apply
    assert "the crew room's 5 secret(s) are deleted too" in run.stderr


def test_destroy_stops_when_it_cannot_list_the_crew_secrets(destroy):
    destroy.respond([("list-agent-spaces", "", 0), ("list-secrets", "", 254)])
    run = destroy.run("destroy.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "the crew room's secrets would be left behind" in run.stderr
    assert not destroy.commands("terraform", "apply")


def test_destroy_says_that_the_cases_and_users_go_too(destroy, tmp_path, stub_bin):
    assert "all cases, their history" in destroy.run("destroy.sh", answer="no\n").stderr
    (tmp_path / "plain").mkdir()
    plain = Scripts(tmp_path / "plain", stub_bin)
    assert "all cases" not in plain.run("destroy.sh", answer="no\n").stderr
def test_destroy_disconnects_the_crew_rooms_own_tool_servers_after_the_agents(destroy):
    prefix = destroy.config("NAME_PREFIX")
    destroy.respond([
        ("list-agent-spaces", "s1\n", 0), ("agentspace/s1", f"{prefix}\n", 0),
        ("list-services", "t1\tt2\tt3\tt4\n", 0), ("service/t1", f"{prefix}\n", 0), ("service/t2", "another-project\n", 0),
        ("service/t3", "None\n", 0), ("service/t4", "", 254),
    ])
    run = destroy.run("destroy.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    (listed,) = destroy.commands("list-services")
    assert "--filter-service-type mcpserver" in listed  # never GitHub or Slack
    assert destroy.commands("deregister-service") == ["aws devops-agent deregister-service --region eu-north-1 --service-id t1"]
    order = [c["command"] for c in destroy.calls()]
    apply = next(i for i, c in enumerate(order) if c.startswith("terraform") and " apply " in c)
    assert order.index(destroy.commands("delete-agent-space")[0]) < order.index(destroy.commands("deregister-service")[0]) < apply
    assert "1 tool server(s) are disconnected too, with their keys: t1" in run.stderr and "service/t4" in run.stderr


def test_destroy_stops_when_it_cannot_list_the_tool_servers(destroy):
    destroy.respond([("list-agent-spaces", "", 0), ("list-services", "", 254)])
    run = destroy.run("destroy.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "left behind with their keys" in run.stderr
    assert not destroy.commands("terraform", "apply")


def test_destroy_asks_first_and_deletes_nothing_without_yes(destroy):
    prefix = destroy.config("NAME_PREFIX")
    destroy.respond([("list-agent-spaces", "s1\n", 0), ("agentspace/s1", f"{prefix}\n", 0),
                     ("list-services", "t1\n", 0), ("service/t1", f"{prefix}\n", 0)])
    run = destroy.run("destroy.sh", answer="no\n")
    assert run.returncode != 0 and "nothing deleted" in run.stderr
    assert not destroy.commands("delete-agent-space") and not destroy.commands("terraform", "apply")
    assert not destroy.commands("delete-secret") and not destroy.commands("deregister-service")


# --- github_setup.sh -------------------------------------------------------------------


@pytest.fixture
def setup(tmp_path, stub_bin):
    return Scripts(tmp_path, stub_bin)


def test_github_setup_keeps_only_the_deploy_branch_policy(setup):
    policies = f"repos/{REPO}/environments/pilot/deployment-branch-policies"
    setup.respond([
        (f"api {policies} --jq", "11 main branch\n12 release/* branch\n13 main tag\n", 0),
        ("rulesets --jq", "", 0),
    ])
    run = setup.run("github_setup.sh")
    assert run.returncode == 0, run.stderr
    assert setup.commands("-X DELETE") == [
        f"gh api -X DELETE {policies}/12",
        f"gh api -X DELETE {policies}/13",
    ]
    assert not setup.commands("-X POST", "deployment-branch-policies")


def test_github_setup_adds_the_deploy_branch_policy_when_missing(setup):
    setup.respond([("deployment-branch-policies --jq", "", 0), ("rulesets --jq", "", 0)])
    assert setup.run("github_setup.sh").returncode == 0
    assert setup.commands("-X POST", "deployment-branch-policies", "-f name=main", "-f type=branch")


def test_github_setup_ruleset_requires_the_given_check(setup):
    setup.respond([("deployment-branch-policies --jq", "", 0), ("rulesets --jq", "", 0)])
    assert setup.run("github_setup.sh", REQUIRED_CHECK="Verify release").returncode == 0
    (call,) = [c for c in setup.calls() if c["command"] == f"gh api -X POST repos/{REPO}/rulesets --input -"]
    ruleset = json.loads(call["stdin"])
    assert ruleset["conditions"]["ref_name"]["include"] == ["refs/heads/main"]
    checks = next(r for r in ruleset["rules"] if r["type"] == "required_status_checks")
    assert checks["parameters"]["required_status_checks"] == [{"context": "Verify release"}]


def test_github_setup_again_keeps_the_approvals_and_checks_a_team_added(setup):
    ruleset = {"id": 99, "bypass_actors": [{"actor_id": 5, "actor_type": "Team", "bypass_mode": "always"}], "rules": [
        {"type": "pull_request", "parameters": {"required_approving_review_count": 2}},
        {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "Security scan"}]}},
        {"type": "required_signatures"},
    ]}
    environment = {"protection_rules": [
        {"type": "wait_timer", "wait_timer": 5},
        {"type": "required_reviewers", "prevent_self_review": True, "reviewers": [{"type": "Team", "reviewer": {"id": 7}}]},
        {"type": "branch_policy"},
    ]}
    setup.respond([("deployment-branch-policies --jq", "", 0), ("rulesets --jq", "99\n", 0), ("-X P", "", 0),
                   ("rulesets/99", json.dumps(ruleset), 0), ("environments/pilot", json.dumps(environment), 0)])
    run = setup.run("github_setup.sh")
    assert run.returncode == 0, run.stderr
    sent = {c["command"].split(" ")[4].split("/", 3)[3]: json.loads(c["stdin"]) for c in setup.calls() if "-X PUT" in c["command"]}
    rules = {r["type"]: r.get("parameters") for r in sent["rulesets/99"]["rules"]}
    assert rules["pull_request"]["required_approving_review_count"] == 2
    assert [c["context"] for c in rules["required_status_checks"]["required_status_checks"]] == ["Security scan", "Tests (no AWS)"]
    assert "required_signatures" in rules and "deletion" in rules
    assert sent["rulesets/99"]["bypass_actors"] == ruleset["bypass_actors"]
    kept = sent["environments/pilot"]
    assert (kept["wait_timer"], kept["reviewers"], kept["prevent_self_review"]) == (5, [{"type": "Team", "id": 7}], True)


def test_github_setup_updates_an_existing_ruleset_and_uploads_project_env(setup):
    setup.respond([("deployment-branch-policies --jq", "", 0), ("rulesets --jq", "99\n", 0)])
    assert setup.run("github_setup.sh").returncode == 0
    (call,) = [c for c in setup.calls() if "-X PUT" in c["command"] and "rulesets/99" in c["command"]]
    assert call["command"] == f"gh api -X PUT repos/{REPO}/rulesets/99 --input -"
    assert json.loads(call["stdin"])["rules"][-1]["parameters"]["required_status_checks"] == [
        {"context": "Tests (no AWS)"}
    ]
    (upload,) = [c for c in setup.calls() if c["command"].startswith("gh variable set PROJECT_ENV")]
    assert upload["stdin"] == (setup.root / "project.env").read_text()


def test_github_setup_keeps_project_env_out_of_a_public_repositorys_logs(setup):
    setup.respond([("--jq .visibility", "public\n", 0), ("deployment-branch-policies --jq", "", 0), ("rulesets --jq", "", 0)])
    assert setup.run("github_setup.sh").returncode == 0
    (upload,) = [c for c in setup.calls() if c["command"].startswith("gh secret set PROJECT_ENV")]
    lines = upload["stdin"].splitlines()
    assert "ENVIRONMENT=pilot" in lines and not [line for line in lines if not line or line.startswith("#")]
    assert not setup.commands("gh variable set PROJECT_ENV")
    assert setup.commands("gh variable delete PROJECT_ENV")


def test_github_setup_of_a_repository_made_private_drops_the_old_secret(setup):
    """The workflows read the secret first, so an old one would hide every later change."""
    setup.respond([("--jq .visibility", "private\n", 0), ("deployment-branch-policies --jq", "", 0), ("rulesets --jq", "", 0)])
    run = setup.run("github_setup.sh")
    assert run.returncode == 0, run.stderr
    assert setup.commands("gh variable set PROJECT_ENV")
    assert setup.commands("gh secret delete PROJECT_ENV") == [f"gh secret delete PROJECT_ENV --repo {REPO}"]


def test_github_setup_makes_a_new_environment_when_github_says_404(setup):
    setup.respond([("-X P", "", 0), ("deployment-branch-policies --jq", "", 0), ("rulesets --jq", "", 0),
                   ("environments/pilot", '{"message":"Not Found","status":"404"}', 1)])
    run = setup.run("github_setup.sh")
    assert run.returncode == 0, run.stderr
    assert setup.commands("-X PUT", "environments/pilot")


@pytest.mark.parametrize("answer", ["", '{"message":"Server Error","status":"502"}'])
def test_github_setup_stops_when_it_cannot_read_the_environment(setup, answer):
    """Writing it anyway would remove the reviewers someone added."""
    setup.respond([("environments/pilot", answer, 1)])
    run = setup.run("github_setup.sh")
    assert run.returncode != 0 and "cannot read the environment pilot" in run.stderr
    assert not setup.commands("-X PUT")


# --- bootstrap.sh --------------------------------------------------------------------------


@pytest.fixture
def bootstrap(tmp_path, stub_bin):
    return Scripts(tmp_path, stub_bin)


# As Terraform prints it, longer than a pipe holds: reading only the start of it used to
# fail now and then, and the bucket was then planned for deletion.
BUCKET_STATE = json.dumps({"resources": [
    {"mode": "managed", "type": "aws_s3_bucket", "name": "state"},
    *({"mode": "managed", "type": "aws_iam_role", "name": f"role{i}"} for i in range(3000)),
]}, indent=2)


NO_BUCKET = "An error occurred (404) when calling the HeadBucket operation: Not Found\n"


def tf_init(scripts: Scripts) -> list[str]:
    return scripts.commands("terraform", " init ")


def test_bootstrap_first_run_creates_the_bucket_then_moves_its_state_into_it(bootstrap):
    bootstrap.respond([("s3api head-bucket", NO_BUCKET, 254)])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    first, second = tf_init(bootstrap)
    assert first.endswith("init -input=false -reconfigure")
    assert "-migrate-state -force-copy" in second and "-backend-config=bucket=" in second
    assert bootstrap.commands("apply", "-var=manage_state_bucket=true")
    assert (bootstrap.root / "terraform/bootstrap/backend_override.tf").is_file()


def test_bootstrap_rerun_after_a_stopped_first_run_keeps_its_local_state(bootstrap):
    state = bootstrap.root / "terraform/bootstrap/terraform.tfstate"
    state.write_text("{}")
    bootstrap.respond([("state pull", BUCKET_STATE, 0)])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    (init,) = tf_init(bootstrap)
    assert "-migrate-state -force-copy" in init
    assert not state.exists()
    assert bootstrap.commands("apply", "-var=manage_state_bucket=true")


def test_bootstrap_rerun_after_a_failed_move_moves_the_local_state_again(bootstrap):
    folder = bootstrap.root / "terraform/bootstrap"
    (folder / "terraform.tfstate").write_text("{}")
    bootstrap.respond([("s3api head-bucket", NO_BUCKET, 254), ("-migrate-state", "", 1)])
    assert bootstrap.run("bootstrap.sh", AUTO_APPROVE="1").returncode != 0
    assert (folder / "terraform.tfstate").exists() and (folder / "backend_override.tf").exists()
    bootstrap.respond([("state pull", BUCKET_STATE, 0)])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    assert "-migrate-state -force-copy" in tf_init(bootstrap)[-1]
    assert not (folder / "terraform.tfstate").exists()


def test_bootstrap_does_not_move_the_empty_state_file_a_finished_move_leaves(bootstrap):
    (bootstrap.root / "terraform/bootstrap/terraform.tfstate").write_text("")
    bootstrap.respond([("state pull", BUCKET_STATE, 0)])
    assert bootstrap.run("bootstrap.sh", AUTO_APPROVE="1").returncode == 0
    (init,) = tf_init(bootstrap)
    assert "-reconfigure" in init and "-migrate-state" not in init


@pytest.mark.parametrize("answer", ["An error occurred (403) when calling the HeadBucket operation: Forbidden\n",
                                    "Connect timeout on endpoint URL\n"])
def test_bootstrap_stops_when_it_cannot_check_the_state_bucket(bootstrap, answer):
    override = bootstrap.root / "terraform/bootstrap/backend_override.tf"
    override.write_text("terraform {}\n")
    bootstrap.respond([("s3api head-bucket", answer, 254)])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "cannot check the state bucket" in run.stderr and answer.strip() in run.stderr
    assert override.exists() and not bootstrap.commands("terraform")


@pytest.mark.parametrize("code", [0, 1])
def test_bootstrap_stops_when_github_does_not_give_the_subject_format(bootstrap, code):
    """A guess would make roles that a repository made after 15 July 2026 cannot use."""
    bootstrap.respond([("customization/sub", "", code)])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "gh auth login" in run.stderr
    assert not bootstrap.commands("terraform")


def test_bootstrap_says_what_an_empty_subject_format_means(bootstrap):
    bootstrap.respond([("customization/sub", "\n", 0)])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "GitHub answered, but did not say" in run.stderr
    assert f"DEPLOY_GITHUB_OIDC_SUB_PREFIX=repo:{REPO} in project.env" in run.stderr
    assert "cannot ask GitHub" not in run.stderr and not bootstrap.commands("terraform")


def test_bootstrap_shows_why_github_refused_and_does_not_use_its_answer(bootstrap):
    bootstrap.respond([("customization/sub", '{"message":"Not Found","status":"404"}', 1, "gh: Not Found (HTTP 404)\n")])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "cannot ask GitHub" in run.stderr and "GitHub says: gh: Not Found (HTTP 404)" in run.stderr
    assert not bootstrap.commands("terraform")


PROVIDER = {"mode": "managed", "type": "aws_iam_openid_connect_provider", "name": "github", "instances": [{"attributes": {}}]}


def test_bootstrap_never_deletes_the_sign_in_entry_of_github(tmp_path, stub_bin):
    """It is one for the whole account: other repositories may use it."""
    scripts = Scripts(tmp_path, stub_bin, {"CREATE_GITHUB_OIDC_PROVIDER": "false"})
    scripts.respond([("state pull", json.dumps({"resources": [PROVIDER]}), 0)])
    run = scripts.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "Set CREATE_GITHUB_OIDC_PROVIDER=true in project.env" in run.stderr
    assert not scripts.commands("terraform", " apply ")
    # Whatever starts Terraform, its plan refuses too.
    block = re.search(r'(?ms)^resource "aws_iam_openid_connect_provider" "github" \{\n(.*?)^\}',
                      (ROOT / "terraform/bootstrap/main.tf").read_text())[1]
    assert re.search(r"prevent_destroy\s*=\s*true", block)


@pytest.mark.parametrize("create,entry", [("true", PROVIDER), ("false", {**PROVIDER, "mode": "data"}), ("false", {**PROVIDER, "instances": []})])
def test_bootstrap_goes_on_when_the_sign_in_entry_stays(tmp_path, stub_bin, create, entry):
    scripts = Scripts(tmp_path, stub_bin, {"CREATE_GITHUB_OIDC_PROVIDER": create})
    scripts.respond([("state pull", json.dumps({"resources": [entry]}), 0)])
    run = scripts.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    assert scripts.commands("terraform", " apply ")


def test_bootstrap_names_the_guide_for_the_next_step(bootstrap):
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode == 0 and "Part 7 of docs/START-HERE.md" in run.stderr and "README" not in run.stderr
    guide = (ROOT / "docs/START-HERE.md").read_text()
    assert "\n## Part 7. Connect GitHub Actions" in guide
    shown = next(line for line in run.stderr.splitlines() if "make github-setup" in line)
    assert shown in guide.splitlines()


def test_bootstrap_takes_the_subject_format_from_project_env_without_asking_github(tmp_path, stub_bin):
    scripts = Scripts(tmp_path, stub_bin, {"DEPLOY_GITHUB_OIDC_SUB_PREFIX": "repo:acme-ab@1/devops-agent@2"})
    run = scripts.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    assert not scripts.commands("gh")
    assert scripts.commands("apply", "-var=github_oidc_sub_prefix=repo:acme-ab@1/devops-agent@2")


def test_bootstrap_of_a_second_environment_leaves_the_shared_bucket_alone(bootstrap):
    (bootstrap.root / "terraform/bootstrap/backend_override.tf").write_text("terraform {}\n")
    bootstrap.respond([("state pull", '{"resources": [{"type": "aws_iam_role", "name": "deploy"}]}', 0)])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    (init,) = tf_init(bootstrap)
    assert "-reconfigure" in init and "-migrate-state" not in init
    assert bootstrap.commands("apply", "-var=manage_state_bucket=false")


@pytest.mark.parametrize("own,manage", [([], "false"), ([{"mode": "managed", "type": "aws_s3_bucket", "name": "state"}], "true"),
                                        ([{"mode": "data", "type": "aws_s3_bucket", "name": "state"}], "false")])
def test_bootstrap_does_not_take_the_bucket_of_help_for_the_state_bucket(bootstrap, own, manage):
    helps = {"mode": "managed", "type": "aws_s3_bucket", "name": "help", "instances": [{"attributes": {"type": "aws_s3_bucket"}}]}
    bootstrap.respond([("state pull", json.dumps({"resources": [helps, *own]}, indent=2), 0)])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    assert bootstrap.commands("apply", f"-var=manage_state_bucket={manage}")


def test_bootstrap_stops_at_a_state_it_cannot_understand(bootstrap):
    bootstrap.respond([("state pull", "not json", 0)])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "cannot understand the bootstrap state" in run.stderr
    assert not bootstrap.commands("terraform", " apply ")


HELP_ON = {"CREW_ENABLED": "true", "CREW_ADMIN_EMAILS": "ops@example.com", "ASSISTANT_ENABLED": "true"}


def with_help(tmp_path, stub_bin, code: int, settings=HELP_ON) -> Scripts:
    """The step that turns the models on is tested in test_help_foundation.py; here it only says that it ran."""
    scripts = Scripts(tmp_path, stub_bin, settings)
    (scripts.root / "scripts/help_models.py").write_text(f"import sys; print('models step', file=sys.stderr); sys.exit({code})\n")
    scripts.respond([("state pull", BUCKET_STATE, 0)])
    return scripts


@pytest.mark.parametrize("code", [0, 1])
def test_bootstrap_turns_the_models_of_help_on_last_and_succeeds_without_them(tmp_path, stub_bin, code):
    scripts = with_help(tmp_path, stub_bin, code)
    run = scripts.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode == 0, run.stderr
    assert run.stderr.index("Bootstrap done.") < run.stderr.index("models step")
    assert ("make bootstrap ONLY=help-models" in run.stderr) == bool(code)
    assert json.loads((scripts.root / "build/bootstrap.tfvars.json").read_text())["assistant_enabled"] is True


def test_bootstrap_without_help_does_not_ask_about_models(tmp_path, stub_bin):
    run = with_help(tmp_path, stub_bin, 0, {}).run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode == 0 and "models step" not in run.stderr


def test_the_models_of_help_can_be_turned_on_without_terraform(tmp_path, stub_bin):
    scripts = with_help(tmp_path, stub_bin, 0)
    run = scripts.run("bootstrap.sh", ONLY="help-models")
    assert run.returncode == 0 and "models step" in run.stderr
    assert not scripts.commands("terraform") and scripts.commands("sts get-caller-identity")
    assert scripts.run("bootstrap.sh", ONLY="everything").returncode != 0
    off = with_help(tmp_path / "off", stub_bin, 0, {}).run("bootstrap.sh", ONLY="help-models")
    assert off.returncode != 0 and "ASSISTANT_ENABLED=true" in off.stderr and "models step" not in off.stderr


def test_bootstrap_rerun_never_plans_to_delete_the_state_bucket(bootstrap):
    (bootstrap.root / "terraform/bootstrap/backend_override.tf").write_text("terraform {}\n")
    bootstrap.respond([("state pull", BUCKET_STATE, 0)])
    for _ in range(3):
        assert bootstrap.run("bootstrap.sh", AUTO_APPROVE="1").returncode == 0
    assert len(bootstrap.commands("apply", "-var=manage_state_bucket=true")) == 3


def test_bootstrap_stops_when_it_cannot_read_its_state(bootstrap):
    bootstrap.respond([("state pull", "", 1)])
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "cannot read the bootstrap state" in run.stderr
    assert not bootstrap.commands("terraform", " apply ")


def test_scripts_refuse_credentials_for_another_account(bootstrap):
    bootstrap.responses.write_text(json.dumps([("sts get-caller-identity", "999999999999\n", 0)]))
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "credentials are for account 999999999999" in run.stderr
    run = bootstrap.run("bootstrap.sh", AUTO_APPROVE="1", GITHUB_ACTIONS="true")  # its log can be public
    assert run.returncode != 0 and "another account" in run.stderr and not re.search(r"\d{12}", run.stdout + run.stderr)
    assert not bootstrap.commands("terraform")


def test_scripts_show_what_aws_says_when_the_sign_in_fails(bootstrap):
    expired = "\nError loading SSO Token: Token for my-sso does not exist\n"
    bootstrap.responses.write_text(json.dumps([("export-credentials", "SECRET", 255, expired)]))
    run = bootstrap.run("bootstrap.sh", AWS_PROFILE="customer-admin")
    assert run.returncode != 0 and "cannot get credentials for profile customer-admin" in run.stderr
    assert "AWS says: Error loading SSO Token: Token for my-sso does not exist" in run.stderr and "SECRET" not in run.stderr
    denied = "An error occurred (ExpiredToken) for arn:aws:iam::123456789012:user/x: The security token is expired\n"
    bootstrap.responses.write_text(json.dumps([("sts get-caller-identity", "", 254, denied)]))
    run = bootstrap.run("bootstrap.sh")
    assert run.returncode != 0 and "no valid AWS credentials" in run.stderr and denied.strip() in run.stderr
    run = bootstrap.run("deploy.sh", GITHUB_ACTIONS="true")  # its log can be public
    assert run.returncode != 0 and "security token is expired" in run.stderr
    assert not re.search(r"\d{12}", run.stdout + run.stderr)
    assert not bootstrap.commands("terraform")


# --- deploy.sh -----------------------------------------------------------------------------


@pytest.fixture
def deploy(tmp_path, stub_bin):
    """deploy.sh with the crew room off; the Lambda package and the live check are left out."""
    scripts = Scripts(tmp_path, stub_bin)
    (scripts.root / "scripts" / "build_lambda.sh").write_text("#!/bin/bash\n")
    (scripts.root / "terraform" / "main").mkdir(parents=True)
    return scripts


def test_a_pull_request_plan_takes_no_lock_and_a_deploy_waits_for_it(deploy):
    assert deploy.run("deploy.sh", PLAN_ONLY="1", CI="true").returncode == 0
    (plan,) = deploy.commands("terraform", " plan ")
    assert "-lock=false" in plan
    run = deploy.run("deploy.sh", AUTO_APPROVE="1", CI="true")
    assert run.returncode == 0, run.stderr
    for command in (deploy.commands("terraform", " plan ")[1], *deploy.commands("terraform", " apply ")):
        assert "-lock-timeout=10m" in command and "-lock=false" not in command


@pytest.mark.parametrize("answer, words", [
    ("An error occurred (404) when calling the HeadBucket operation: Not Found", "not found. Run: make bootstrap"),
    ("An error occurred (403) when calling the HeadBucket operation: Forbidden", "cannot check the state bucket"),
    ("Could not connect to the endpoint URL", "Could not connect to the endpoint URL"),
])
def test_deploy_says_why_it_cannot_use_the_state_bucket(deploy, answer, words):
    deploy.respond([("head-bucket", answer, 254)])
    run = deploy.run("deploy.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and words in run.stderr
    assert ("make bootstrap" in run.stderr) is ("(404)" in answer)
    assert not deploy.commands("terraform")


CREW_STATE = json.dumps({"resources": [{"type": "aws_dynamodb_table", "name": "crew"}]}, indent=2)


def test_the_crew_room_cannot_be_turned_off_while_it_has_agents(deploy):
    prefix = deploy.config("NAME_PREFIX")
    deploy.respond([("state pull", CREW_STATE, 0), ("list-agent-spaces", "s1\ts2\n", 0),
                    ("agentspace/s1", f"{prefix}\n", 0), ("agentspace/s2", "None\n", 0)])
    run = deploy.run("deploy.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "still has 1 agent(s)" in run.stderr
    assert not deploy.commands("terraform", " plan ")


def test_turning_the_crew_room_off_names_the_agent_spaces_it_could_not_read(deploy):
    deploy.respond([("state pull", CREW_STATE, 0), ("list-agent-spaces", "s1\n", 0), ("agentspace/s1", "", 254)])
    run = deploy.run("deploy.sh", AUTO_APPROVE="1")
    assert run.returncode != 0 and "agentspace/s1 (delete it in the AWS Ops Agent console" in run.stderr
    assert "0 agent(s)" not in run.stderr
    assert not deploy.commands("terraform", " plan ")


def test_an_empty_crew_room_can_be_turned_off(deploy):
    deploy.respond([("state pull", CREW_STATE, 0), ("list-agent-spaces", "s2\n", 0), ("agentspace/s2", "None\n", 0)])
    for how in ({"PLAN_ONLY": "1", "CI": "true"}, {"AUTO_APPROVE": "1"}):  # said in the pull request's plan as well
        run = deploy.run("deploy.sh", **how)
        assert run.returncode == 0, run.stderr
        assert f"{deploy.config('NAME_PREFIX')}-crew-*" in run.stderr and "all cases and their history" in run.stderr
        assert f"{deploy.config('NAME_PREFIX')}-slack-*" in run.stderr
    assert deploy.commands("terraform", " apply ") and not deploy.commands("aws", "secretsmanager")


def test_turning_the_crew_room_off_tells_what_stays_behind_elsewhere(deploy):
    prefix = deploy.config("NAME_PREFIX")
    empty = [("state pull", CREW_STATE, 0), ("list-agent-spaces", "", 0)]
    deploy.respond([*empty, ("list-services", "t1\tt2\tt3\n", 0), ("service/t1", f"{prefix}\n", 0), ("service/t2", "None\n", 0),
                    ("service/t3", "", 254), ("dynamodb query", "210987654321\t333333333333\n", 0)])
    run = deploy.run("deploy.sh", PLAN_ONLY="1", CI="true")
    assert run.returncode == 0, run.stderr
    assert "2 tool server(s) of the crew room stay in AWS Ops Agent with their keys: t1 t3." in run.stderr
    assert "2 other AWS account(s) are still connected" in run.stderr and f"{prefix}-crew-account" in run.stderr
    assert "210987654321" not in run.stderr  # this repository's logs may be public
    deploy.respond([*empty, ("list-services", "", 254), ("dynamodb query", "", 254)])
    run = deploy.run("deploy.sh", AUTO_APPROVE="1")
    assert run.returncode == 0 and "cannot list tool servers" in run.stderr and "cannot see which other AWS accounts" in run.stderr
    deploy.respond([*empty, ("list-services", "None\n", 0), ("dynamodb query", "None\n", 0)])
    run = deploy.run("deploy.sh", AUTO_APPROVE="1")
    assert run.returncode == 0 and "tool server" not in run.stderr and "other AWS account" not in run.stderr


def test_a_stack_without_a_crew_room_hears_nothing_about_its_secrets(deploy):
    run = deploy.run("deploy.sh", AUTO_APPROVE="1")
    assert run.returncode == 0 and "Secrets Manager" not in run.stderr


# --- check_live.sh -------------------------------------------------------------------------


@pytest.fixture
def crew_site():
    """A web server that answers like the crew room; change `answers` to break it."""
    answers = {
        "/": (200, "<title>Crew Room</title>"),
        "/app.js": (200, "export {}"),
        "/api/config": (200, '{"clientId": "abc"}'),
        "/api/board": (401, "{}"),
    }

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            status, text = answers.get(self.path, (404, ""))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/", answers
    server.shutdown()


def check_live(url: str) -> subprocess.CompletedProcess:
    return subprocess.run([ROOT / "scripts" / "check_live.sh", url], capture_output=True, text=True,
                          env={**os.environ, "CHECK_LIVE_SECONDS": "0"}, timeout=60)


def test_live_check_passes_a_working_crew_room(crew_site):
    run = check_live(crew_site[0])
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize("path, answer", [
    ("/", (502, "Internal Server Error")),
    ("/", (200, "another page")),
    ("/app.js", (404, "")),
    ("/api/config", (200, "{}")),
    ("/api/board", (200, "{}")),  # data open to anyone
])
def test_live_check_fails_on_a_broken_or_open_crew_room(crew_site, path, answer):
    crew_site[1][path] = answer
    run = check_live(crew_site[0])
    assert run.returncode == 1 and f"{path} answered {answer[0]}" in run.stderr


# --- smoke_test.py -------------------------------------------------------------------------


@pytest.mark.parametrize("rules, words", [
    ([(" init ", "", 1)], "cannot open the Terraform state"),
    ([(" output ", "", 1)], "cannot read the Terraform state"),
    ([(" output ", "{}", 0)], "nothing is deployed yet"),
])
def test_the_smoke_test_says_in_words_what_is_missing(tmp_path, stub_bin, rules, words):
    scripts = Scripts(tmp_path, stub_bin)
    (scripts.root / "src").symlink_to(ROOT / "src")
    scripts.respond(rules)
    run = subprocess.run([sys.executable, str(scripts.root / "scripts" / "smoke_test.py")], capture_output=True, text=True,
                         env={"PATH": f"{stub_bin}:/usr/bin:/bin", "HOME": str(tmp_path), "STUB_LOG": str(scripts.log),
                              "STUB_RESPONSES": str(scripts.responses)})
    assert run.returncode != 0
    assert words in run.stderr and "Traceback" not in run.stderr
