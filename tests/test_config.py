import importlib.metadata
import json
import re
import subprocess
import sys
import textwrap
import urllib.error
from types import SimpleNamespace as NS

import pytest

import config as c

EXAMPLE = (c.ROOT / "project.env.example").read_text()


def env(**overrides):
    values = c.parse_env_file(EXAMPLE)
    values.update({k: str(v) for k, v in overrides.items()})
    return values


def errors_of(values):
    with pytest.raises(c.ConfigError) as exc:
        c.load(values)
    return "\n".join(exc.value.errors)


def test_example_file_is_valid():
    cfg = c.load(env())
    assert cfg["AWS_REGION"] == "eu-north-1"
    assert cfg["ALARM_NAME_PREFIXES"] == ["symptom-"]
    assert cfg.state_bucket == "acme-orders-tfstate-123456789012"
    assert cfg.name_prefix == "acme-orders-pilot"
    assert cfg["AGENT_SPACE_DESCRIPTION"] == "Acme AB acme-orders (pilot)"


def test_every_schema_key_is_documented_in_example():
    documented = set(c.parse_env_file(EXAMPLE))
    assert documented == set(c.SCHEMA_BY_KEY)


def test_parser_handles_quotes_comments_and_export():
    parsed = c.parse_env_file('export A_B="x # y"\nC=v # note\n# c\n\nD=\'q\'\nE=http://x/#frag\nF="Acme AB" # comment\n')
    assert parsed == {"A_B": "x # y", "C": "v", "D": "q", "E": "http://x/#frag", "F": "Acme AB"}
    with pytest.raises(c.ConfigError, match="unterminated"):
        c.parse_env_file('A="x\n')
    with pytest.raises(c.ConfigError, match="after the closing quote"):
        c.parse_env_file('A="x" y\n')


def test_bom_is_ignored(tmp_path):
    f = tmp_path / "project.env"
    f.write_text(EXAMPLE, encoding="utf-8-sig")
    assert c.load_file(f)["PROJECT_NAME"] == "acme-orders"


def test_name_length_and_tag_characters():
    assert "36 or less" in errors_of(env(PROJECT_NAME="a" * 30, ENVIRONMENT="nonprod"))
    assert c.load(env(CUSTOMER_NAME="Åhléns Göteborg AB"))["CUSTOMER_NAME"] == "Åhléns Göteborg AB"
    assert "CUSTOMER_NAME" in errors_of(env(CUSTOMER_NAME="Acme & Co"))


def test_offline_render_needs_no_token():
    out = c.render_tfvars(c.load(env(GITHUB_MODE="token")), resolve_github=False, github_token=None)
    assert out["github_repositories"][0]["name"] == "orders-service"


def test_reserved_concurrency_default_is_no_reservation():
    assert c.render_tfvars(c.load(env()))["alarm_trigger_reserved_concurrency"] == -1
    assert c.render_tfvars(c.load(env(ALARM_TRIGGER_RESERVED_CONCURRENCY="5")))["alarm_trigger_reserved_concurrency"] == 5


def test_parser_rejects_duplicates_and_garbage():
    with pytest.raises(c.ConfigError):
        c.parse_env_file("A=1\nA=2\n")
    with pytest.raises(c.ConfigError):
        c.parse_env_file("not a line\n")
    with pytest.raises(c.ConfigError):
        c.parse_env_file("lower=1\n")


@pytest.mark.parametrize("secret", [
    "ghp_" + "a" * 36,
    "github_pat_" + "B" * 40,
    "AKIA" + "ABCDEFGHIJKLMNOP",
    "xoxb-1234567890-abc",
])
def test_secrets_are_refused(secret):
    assert "looks like a secret" in errors_of(env(CUSTOMER_NAME=secret))


def test_required_and_format_errors_are_all_reported():
    values = env(AWS_ACCOUNT_ID="123", PROJECT_NAME="Bad_Name")
    del values["CUSTOMER_NAME"]
    text = errors_of(values)
    assert "AWS_ACCOUNT_ID" in text and "PROJECT_NAME" in text and "CUSTOMER_NAME: required" in text


def test_unknown_key_is_an_error():
    assert "unknown setting" in errors_of(env(GITHUB_REPO="x"))


def test_cross_field_rules():
    assert "IDC_INSTANCE_ARN" in errors_of(env(OPERATOR_AUTH="idc"))
    assert "GITHUB_REPOS" in errors_of(env(GITHUB_MODE="app", GITHUB_REPOS=""))
    assert "duplicates" in errors_of(env(GITHUB_MODE="token", GITHUB_REPOS="a,a"))
    assert "DEDUP_WINDOW_MINUTES" in errors_of(env(DEDUP_WINDOW_MINUTES="0"))
    assert "monitoring account" in errors_of(env(SOURCE_ACCOUNT_ROLE_ARNS="arn:aws:iam::123456789012:role/x"))


def test_warnings_for_non_eu_region_and_directed_actions():
    cfg = c.load(env(AWS_REGION="us-east-1", DIRECTED_ACTIONS_ENABLED="true"))
    assert any("outside the EU" in w for w in cfg.warnings)
    assert any("DIRECTED_ACTIONS_ENABLED" in w for w in cfg.warnings)
    assert any("no role that may" in w for w in cfg.warnings)


@pytest.mark.parametrize("region, unknown, outside", [
    ("eu-north-1", False, False), ("eu-west-3", False, False), ("us-east-1", False, True),
    ("eu-south-1", True, False),  # a real Region, without the agent service
    ("eu-nort-1", True, False),   # a typing mistake is not "outside the EU"
    ("us-west-1", True, True),
])
def test_a_region_the_agent_is_not_in_is_a_warning(region, unknown, outside):
    warnings = c.load(env(AWS_REGION=region)).warnings  # not an error: AWS adds Regions
    assert [f"not known to be available in {region}" in w for w in warnings].count(True) == unknown
    assert ["outside the EU" in w for w in warnings].count(True) == outside


@pytest.mark.parametrize("key, value, words", [
    ("ENVIRONMENT", "Production", "starts with a letter, at most 16 characters, like prod"),
    ("AWS_REGION", "Stockholm", "a Region code, like eu-north-1"),
    ("PROJECT_NAME", "3m-ops", "starts with a letter"),
    ("MAX_INVESTIGATIONS_PER_DAY", "ten", "'ten' is not a whole number"),
])
def test_a_refused_value_comes_with_what_is_allowed(key, value, words):
    assert words in errors_of(env(**{key: value}))


def test_every_setting_with_a_format_says_which():
    assert [v.key for v in c.SCHEMA if v.pattern and not v.help] == []


def test_bool_parsing():
    assert c.load(env(SKILLS_ENABLED="no"))["SKILLS_ENABLED"] is False
    assert "expected true or false" in errors_of(env(SKILLS_ENABLED="maybe"))


def test_backend_render():
    text = c.render_backend(c.load(env(TF_STATE_BUCKET="my-bucket")))
    assert 'bucket       = "my-bucket"' in text
    assert 'key          = "devops-agent/acme-orders-pilot.tfstate"' in text
    assert "use_lockfile = true" in text


def test_tfvars_github_off_needs_no_network():
    def boom(*_):
        raise AssertionError("no network expected")
    out = c.render_tfvars(c.load(env()), http_get=boom, aws_cli=boom)
    assert out["github_mode"] == "off" and out["github_repositories"] == []
    assert out["tags"]["Customer"] == "Acme AB"
    json.dumps(out)


def test_tfvars_token_mode_resolves_repo_ids():
    calls = []

    def http_get(url, headers):
        calls.append((url, headers.get("Authorization")))
        return {"id": 1000 + len(calls)}

    out = c.render_tfvars(c.load(env(GITHUB_MODE="token")), github_token="tkn", http_get=http_get)
    assert out["github_repositories"] == [
        {"name": "orders-service", "id": "1001"},
        {"name": "platform-infra", "id": "1002"},
    ]
    assert calls[0] == ("https://api.github.com/repos/acme-ab/orders-service", "Bearer tkn")
    assert out["github_service_id"] == ""  # created by Terraform


def test_tfvars_token_mode_requires_token():
    with pytest.raises(c.ConfigError, match="DEVOPS_AGENT_GITHUB_TOKEN"):
        c.render_tfvars(c.load(env(GITHUB_MODE="token")), github_token=None)


def test_tfvars_app_mode_finds_registration():
    def aws_cli(args):
        assert args[:2] == ["devops-agent", "list-services"]
        return {"services": [
            {"serviceId": "svc-other", "serviceType": "github", "additionalServiceDetails": {"github": {"owner": "someone"}}},
            {"serviceId": "svc-1", "serviceType": "github", "additionalServiceDetails": {"github": {"owner": "Acme-AB"}}},
        ]}

    out = c.render_tfvars(c.load(env(GITHUB_MODE="app")), http_get=lambda u, h: {"id": 7}, aws_cli=aws_cli)
    assert out["github_service_id"] == "svc-1"


def test_tfvars_app_mode_without_registration_explains_next_step():
    with pytest.raises(c.ConfigError, match="Register GitHub once"):
        c.render_tfvars(c.load(env(GITHUB_MODE="app")), http_get=lambda u, h: {"id": 7}, aws_cli=lambda a: {"services": []})


def test_repo_lookup_errors_hint_at_token():
    def http_get(url, headers):
        raise urllib.error.HTTPError(url, 404, "nf", {}, None)

    with pytest.raises(c.ConfigError, match="private repository"):
        c.resolve_repo_ids("o", ["r"], None, http_get)


def test_bootstrap_requires_deploy_repository():
    with pytest.raises(c.ConfigError, match="DEPLOY_GITHUB_REPOSITORY"):
        c.render_bootstrap_tfvars(c.load(env(DEPLOY_GITHUB_REPOSITORY="")))
    out = c.render_bootstrap_tfvars(c.load(env()))
    assert out["github_repository"] == "acme-ab/devops-agent"
    assert out["create_github_oidc_provider"] is True
    assert out["github_token_mode"] is False
    assert c.render_bootstrap_tfvars(c.load(env(GITHUB_MODE="token")))["github_token_mode"] is True


def test_cli_get_and_validate(tmp_path, capsys):
    f = tmp_path / "project.env"
    f.write_text(EXAMPLE)
    assert c.main(["--env-file", str(f), "validate"]) == 0
    assert c.main(["--env-file", str(f), "get", "ALARM_NAME_PREFIXES"]) == 0
    assert c.main(["--env-file", str(f), "get", "CREATE_SMOKE_TEST_ALARM"]) == 0
    assert capsys.readouterr().out.splitlines() == ["symptom-", "true"]
    assert c.main(["--env-file", str(tmp_path / "missing.env"), "validate"]) == 2


def test_a_missing_settings_file_says_how_to_make_it_in_this_kind_of_repository(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(c, "ROOT", tmp_path)
    assert c.main(["--env-file", str(tmp_path / "project.env"), "validate"]) == 2
    assert "cp project.env.example project.env" in capsys.readouterr().err
    (tmp_path / "release.json").write_text("{}")  # a customer repository runs a release
    assert c.main(["--env-file", str(tmp_path / "project.env"), "validate"]) == 2
    err = capsys.readouterr().err
    assert "make project.env" in err and "cp " not in err


def test_validate_names_values_of_the_example_and_a_missing_repository(tmp_path, capsys):
    f = tmp_path / "project.env"

    def warnings(**settings):
        f.write_text("".join(f"{k}={v}\n" for k, v in env(**settings).items()))
        assert c.main(["--env-file", str(f), "validate"]) == 0
        return [line for line in capsys.readouterr().err.splitlines() if "example" in line or "is empty: make" in line]

    own = {"AWS_ACCOUNT_ID": "111122223333", "DEPLOY_GITHUB_REPOSITORY": "acme/ops"}
    assert [w.split()[1] for w in warnings()] == ["AWS_ACCOUNT_ID", "DEPLOY_GITHUB_REPOSITORY"]
    assert warnings(**own) == []
    assert [w.split()[1] for w in warnings(**own, GITHUB_MODE="app")] == ["GITHUB_OWNER", "GITHUB_REPOS"]
    assert "DEPLOY_GITHUB_REPOSITORY is empty" in warnings(**{**own, "DEPLOY_GITHUB_REPOSITORY": ""})[0]


def test_reviews_off_says_that_crew_room_agents_have_their_own_switch():
    crew = {"CREW_ENABLED": "true", "CREW_ADMIN_EMAILS": "ops@example.com", "GITHUB_MODE": "app"}
    said = "\n".join(c.load(env(**crew, GITHUB_CODE_REVIEW="false")).warnings)
    assert "holds for new agents" in said and "Check every change" in said
    assert "Check every change" not in "\n".join(c.load(env(**crew)).warnings)


def test_repo_entries_with_ids_skip_lookup():
    def http_get(url, headers):
        assert url.endswith("/platform-infra")
        return {"id": 55}

    out = c.render_tfvars(c.load(env(GITHUB_MODE="app", GITHUB_SERVICE_ID="svc", GITHUB_REPOS="orders-service:123,platform-infra")),
                          http_get=http_get)
    assert out["github_repositories"] == [{"name": "orders-service", "id": "123"}, {"name": "platform-infra", "id": "55"}]
    assert "duplicates" in errors_of(env(GITHUB_MODE="app", GITHUB_REPOS="a:1,a:2"))


def test_code_review_setting_is_rendered():
    assert c.render_tfvars(c.load(env()))["github_code_review"] is True
    assert c.render_tfvars(c.load(env(GITHUB_CODE_REVIEW="false")))["github_code_review"] is False


def test_crew_needs_operators_and_renders():
    assert "CREW_ADMIN_EMAILS" in errors_of(env(CREW_ENABLED="true"))
    assert "CREW_ADMIN_EMAILS" in errors_of(env(CREW_ENABLED="true", CREW_ADMIN_EMAILS="not-an-email"))
    cfg = c.load(env(CREW_ENABLED="true", CREW_ADMIN_EMAILS="ops@acme.se", GITHUB_MODE="app", GITHUB_REPOS=""))
    out = c.render_tfvars(cfg, resolve_github=False)
    assert out["crew_enabled"] is True and out["crew_admin_emails"] == ["ops@acme.se"]
    assert out["github_repositories"] == []
    off = c.load(env(CREW_ENABLED="true", CREW_ADMIN_EMAILS="ops@acme.se"))
    assert any("GITHUB_MODE=app" in w for w in off.warnings)


def test_the_desktop_app_comes_from_where_the_product_came_from(tmp_path):
    assert c.product_repository(tmp_path) == ""
    (tmp_path / "starter").mkdir()
    (tmp_path / "starter" / "VERSION").write_text("# pinned\nrepository=vendor/product\nversion=v1.0.0\nsha256=\n")
    assert c.product_repository(tmp_path) == "vendor/product"  # a fork
    marker = tmp_path / ".release-version"
    marker.write_text(f"acme-ab/mirror.of_it v1.2.0 {'a' * 64}\n")
    assert c.product_repository(tmp_path) == "acme-ab/mirror.of_it"  # a customer whose VERSION names a mirror
    marker.write_text("something else\n")
    assert c.product_repository(tmp_path) == ""


def test_another_repository_for_the_desktop_app_can_be_named_without_the_bootstrap():
    named = c.load(env(CREW_APP_REPOSITORY="acme-ab/apps"))
    assert c.render_tfvars(named, resolve_github=False)["crew_app_repository"] == "acme-ab/apps"
    assert c.render_tfvars(c.load(env()), resolve_github=False)["crew_app_repository"] == c.product_repository() != ""
    assert "crew_app_repository" not in c.render_bootstrap_tfvars(named)
    assert "CREW_APP_REPOSITORY" in errors_of(env(CREW_APP_REPOSITORY="https://github.com/acme-ab/apps"))


def test_disk_remediation_needs_a_contact_and_renders():
    assert "FIRST_CONTACT_EMAILS" in errors_of(env(DISK_REMEDIATION_ENABLED="true"))
    assert "OWNER_CONTACTS" in errors_of(env(DISK_REMEDIATION_ENABLED="true", OWNER_CONTACTS="payments"))
    assert "DISK_GROW_PERCENT" in errors_of(env(DISK_GROW_PERCENT="500"))
    assert "FIRST_CONTACT_EMAILS" in errors_of(env(DISK_REMEDIATION_ENABLED="true", OWNER_CONTACTS="payments=pay@acme.se"))
    assert "once" in errors_of(env(FIRST_CONTACT_EMAILS="ops@acme.se", OWNER_CONTACTS="payments=OPS@acme.se"))
    cfg = c.load(env(DISK_REMEDIATION_ENABLED="true", FIRST_CONTACT_EMAILS="ops@acme.se",
                     OWNER_CONTACTS="payments=pay@acme.se", DISK_MAX_GIB="500"))
    out = c.render_tfvars(cfg, resolve_github=False)
    assert out["disk_remediation_enabled"] is True and out["owner_contacts"] == ["payments=pay@acme.se"]
    assert out["disk_max_gib"] == 500 and out["disk_grow_percent"] == 50 and out["first_contact_emails"] == ["ops@acme.se"]


def test_slack_without_the_crew_room_is_flagged():
    slack_only = c.load(env(SLACK_TEAM_ID="T0123ABCD9"))
    assert any("SLACK_TEAM_ID is ignored unless CREW_ENABLED=true" in w for w in slack_only.warnings)
    with_crew = c.load(env(SLACK_TEAM_ID="T0123ABCD9", CREW_ENABLED="true", CREW_ADMIN_EMAILS="ops@acme.se"))
    assert not any("SLACK_TEAM_ID" in w for w in with_crew.warnings)


def test_mask_hides_every_address_in_the_settings(tmp_path, capsys):
    text = EXAMPLE
    for line in ("ALERT_EMAILS=Ops@Example.com", "CREW_ENABLED=true", "CREW_ADMIN_EMAILS=ana@example.com,li@example.com",
                 "FIRST_CONTACT_EMAILS=first@example.com", "OWNER_CONTACTS=payments=lead@example.com"):
        key = line.split("=", 1)[0]
        text = "\n".join(line if row.startswith(key + "=") else row for row in text.splitlines())
    (tmp_path / "project.env").write_text(text)
    assert c.main(["--env-file", str(tmp_path / "project.env"), "mask"]) == 0
    masked = {row.removeprefix("::add-mask::") for row in capsys.readouterr().out.splitlines()}
    assert masked == {"Ops@Example.com", "ops@example.com", "ana@example.com", "li@example.com",
                      "first@example.com", "lead@example.com", "123456789012"}


def test_mask_hides_every_account_number_in_the_settings(tmp_path, capsys):
    """The log of a deploy is full of ARNs, and a public repository's log is public."""
    path = tmp_path / "project.env"
    path.write_text("# 999999999999\nexport AWS_ACCOUNT_ID='111122223333' # ours\nGITHUB_REPOS=orders:1471741576\n"
                    "TF_STATE_BUCKET=acme-tfstate-111122223333\nno setting\n"
                    "SOURCE_ACCOUNT_ROLE_ARNS=arn:aws:iam::444455556666:role/a,arn:aws:iam::777788889999:role/b\n")
    assert c.main(["--env-file", str(path), "mask"]) == 0
    assert capsys.readouterr().out.splitlines() == [f"::add-mask::{n}" for n in ("111122223333", "444455556666", "777788889999")]


def test_mask_hides_the_addresses_of_a_file_with_mistakes_too(tmp_path, capsys):
    """The next step prints the mistakes, with the addresses in them."""
    path = tmp_path / "project.env"
    path.write_text("CREW_ADMIN_EMAILS=Ops@example.com;dev@example.com\nOWNER_CONTACTS='a=li@example.com'\nno setting\n")
    assert c.main(["--env-file", str(path), "mask"]) == 0
    out, err = capsys.readouterr()
    assert {row.removeprefix("::add-mask::") for row in out.splitlines()} == {
        "Ops@example.com", "ops@example.com", "dev@example.com", "li@example.com"}
    assert err == ""
    assert c.main(["--env-file", str(path), "validate"]) == 2


def starter_job(name, workflow="ci"):
    """The text of one job of a starter workflow."""
    text = (c.ROOT / f"starter/.github/workflows/{workflow}.yml").read_text()
    return re.search(rf"(?ms)^  {name}:\n.*?(?=^  \w+:\n|\Z)", text)[0]


def last_script(text):
    return textwrap.dedent(text[text.rindex("        run: |\n") + len("        run: |\n"):])


def test_starter_plans_every_pull_request_run_and_cancels_the_older_ones():
    """GitHub looks at the newest "Verify release". A run for a label that skipped the plan
    passed while the plan of the run before it was still going, or had failed."""
    condition = re.search(r"    if: \$\{\{ (.*AWS_PLAN_ROLE_ARN.*) \}\}", starter_job("plan"))[1]
    condition = condition.replace("&&", "and").replace("||", "or")

    def plans(action, label="", role="arn", fork=False, event_name="pull_request"):
        pull = NS(head=NS(repo=NS(full_name="someone/fork" if fork else "acme-ab/devops-agent")))
        event = NS(action=action, label=NS(name=label), pull_request=pull)
        github = NS(event=event, event_name=event_name, repository="acme-ab/devops-agent")
        return eval(condition, {"github": github, "vars": NS(AWS_PLAN_ROLE_ARN=role)})

    assert plans("opened") and plans("synchronize") and plans("unlabeled", "needs-bootstrap")
    assert plans("labeled", "auto-merge") and plans("unlabeled", "auto-merge")
    assert not plans("opened", role="") and not plans("opened", fork=True) and not plans("", event_name="workflow_dispatch")
    head = (c.ROOT / "starter/.github/workflows/ci.yml").read_text().split("\njobs:\n")[0]
    assert "\nconcurrency:\n  group: ci-${{ github.event.pull_request.number" in head
    assert "\n  cancel-in-progress: true" in head
    types = re.search(r"types: \[(.*)\]", head)[1].split(", ")
    assert {"labeled", "unlabeled", "auto_merge_enabled", "auto_merge_disabled"} < set(types)


@pytest.mark.parametrize("labels, auto_merge, itself", [
    (["upgrade", "auto-merge"], None, True),  # the runs that start before `gh pr merge --auto`
    (["upgrade", "auto-merge"], {"merge_method": "squash"}, True),
    (["upgrade"], {"merge_method": "squash"}, True),  # the label was removed: GitHub still merges it
    (["upgrade", "needs-review"], None, False),
])
def test_the_starter_knows_an_update_that_merges_itself_without_its_label(labels, auto_merge, itself):
    condition = re.search(r"AUTO_MERGE: \$\{\{ (.*) \}\}", starter_job("verify"))[1]
    for old, new in ((".labels.*.name", ".labels"), ("!= null", "is not None"), ("||", "or")):
        assert old in condition
        condition = condition.replace(old, new)
    github = NS(event=NS(pull_request=NS(labels=labels, auto_merge=auto_merge)))
    assert eval(condition, {"github": github, "contains": lambda items, item: item in items}) is itself


@pytest.mark.parametrize("planned", [True, False])
def test_the_starter_says_whether_anything_was_planned(tmp_path, planned):
    """GITHUB_MODE=token: `make plan` ends well, and nothing was planned."""
    job = starter_job("plan")
    assert "planned: ${{ steps.planned.outputs.planned }}" in job and "        id: planned\n" in job
    assert "PLANNED: ${{ needs.plan.outputs.planned }}" in starter_job("verify")
    assert '-out="$BUILD/main.tfplan"' in (c.ROOT / "scripts/deploy.sh").read_text()
    assert 'BUILD="$ROOT/build"' in (c.ROOT / "scripts/lib.sh").read_text()
    (tmp_path / ".release/build").mkdir(parents=True)
    if planned:
        (tmp_path / ".release/build/main.tfplan").write_text("plan")
    out = tmp_path / "out"
    out.touch()
    script = re.search(r"        id: planned\n        run: (.*)", job)[1]
    subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=tmp_path, check=True,
                   env={"GITHUB_OUTPUT": str(out), "PATH": "/usr/bin:/bin"})
    assert out.read_text() == ("planned=true\n" if planned else "")


@pytest.mark.parametrize("check, plan, planned, auto_merge, passes", [
    ("success", "success", "true", "true", True),
    ("success", "failure", "", "true", False),
    ("success", "cancelled", "", "true", False),
    ("success", "failure", "", "false", False),
    ("success", "", "", "false", False),
    ("failure", "skipped", "", "false", False),
    ("cancelled", "skipped", "", "true", False),
    ("success", "skipped", "", "true", False),  # no plan role: an update does not install itself
    ("success", "skipped", "", "false", True),  # the first pull request, before make github-setup
    ("success", "success", "", "true", False),  # GITHUB_MODE=token: the job ends well without a plan
    ("success", "success", "", "false", True),
])
def test_the_required_check_of_the_starter_needs_the_plan(check, plan, planned, auto_merge, passes):
    job = starter_job("verify")
    assert "'Verify release'" in job and "    needs: [check, plan]\n" in job
    assert "    if: ${{ always() }}\n" in job  # GitHub counts a skipped job as passed
    run = subprocess.run(["bash", "-eo", "pipefail", "-c", last_script(job)], capture_output=True, text=True,
                         env={"CHECK": check, "PLAN": plan, "PLANNED": planned, "AUTO_MERGE": auto_merge, "PATH": "/usr/bin:/bin"})
    assert (run.returncode == 0) is passes, run.stdout
    assert ("::error::" in run.stdout) is not passes
    assert ("the plan are fine" in run.stdout) is (passes and planned == "true")
    assert ("nothing was planned" in run.stdout) is (passes and planned != "true")


@pytest.mark.parametrize("role, branch, words", [
    ("arn", "main", ""), ("", "main", "AWS_DEPLOY_ROLE_ARN is missing"), ("arn", "trial", "is for the branch trial")])
def test_a_starter_deploy_that_deploys_nothing_is_red(tmp_path, role, branch, words):
    (tmp_path / ".release" / "scripts").mkdir(parents=True)
    (tmp_path / ".release" / "scripts" / "config.py").write_text((c.ROOT / "scripts/config.py").read_text())
    (tmp_path / ".release" / "project.env").write_text(EXAMPLE)
    (tmp_path / "project.env").write_text(EXAMPLE)
    script = "python3() { \"$PYTHON\" \"$@\"; }\n" + last_script(starter_job("config", "deploy"))
    run = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=tmp_path, capture_output=True, text=True,
                         env={"PYTHON": sys.executable, "PATH": "/usr/bin:/bin", "DEPLOY_ROLE": role,
                              "GITHUB_REF_NAME": branch, "GITHUB_OUTPUT": str(tmp_path / "out")})
    assert (run.returncode == 0) is not words, run.stderr
    assert words in run.stdout


def test_workflows_never_print_project_env_from_a_variable_alone():
    for folder, mask in ((".github", "config.py mask"), ("starter/.github", "::add-mask::$address")):
        for name in ("ci", "deploy"):
            text = (c.ROOT / folder / "workflows" / f"{name}.yml").read_text()
            writes = text.count("> project.env\n")
            assert writes == 2 and text.count("secrets.PROJECT_ENV || vars.PROJECT_ENV") == writes
            assert text.count(mask) == writes


def test_the_starter_hides_every_account_number_in_the_log(tmp_path):
    (tmp_path / "project.env").write_text("# 999988887777\nAWS_ACCOUNT_ID=111122223333\nPEERS=444455556666,777788889999\nROLE=arn:aws:iam::111122223333:role/x\nNOT=1234567890123\n")
    for name in ("ci", "deploy"):
        text = (c.ROOT / "starter/.github/workflows" / f"{name}.yml").read_text()
        steps = re.findall(r"( +\{ grep -v .*?done\n)", text, re.DOTALL)
        assert len(steps) == 2 and steps[0] == steps[1]
        run = subprocess.run(["bash", "-eo", "pipefail", "-c", steps[0]], cwd=tmp_path, capture_output=True, text=True, check=True)
        assert {row.removeprefix("::add-mask::") for row in run.stdout.splitlines()} == {"111122223333", "444455556666", "777788889999"}


def test_every_library_in_the_lambda_package_is_pinned():
    lines = (c.ROOT / "src" / "requirements.txt").read_text().splitlines()
    pinned = {line.split("==")[0] for line in lines if line and not line.startswith("#")}
    needed, todo = set(), ["boto3"]
    while todo:
        name = todo.pop()
        if name in needed:
            continue
        needed.add(name)
        requires = importlib.metadata.requires(name) or []
        todo += [re.match(r"[\w.-]+", r)[0].lower() for r in requires if "extra ==" not in r]
    assert pinned == needed


def test_cost_and_concurrency_settings_reach_terraform():
    cfg = c.load(env(MONTHLY_AGENT_HOURS_ALERT=100, CREW_RESERVED_CONCURRENCY=20, ALERT_EMAILS="ops@example.com"))
    tfvars = c.render_tfvars(cfg, resolve_github=False)
    assert (tfvars["monthly_agent_hours_alert"], tfvars["crew_reserved_concurrency"]) == (100, 20)
    assert c.render_tfvars(c.load(env()), resolve_github=False)["crew_reserved_concurrency"] == -1
    assert "MONTHLY_AGENT_HOURS_ALERT" in errors_of(env(MONTHLY_AGENT_HOURS_ALERT=0))
    assert not [w for w in cfg.warnings if "ALERT_EMAILS" in w]
    assert [w for w in c.load(env()).warnings if "ALERT_EMAILS is empty" in w]


def test_the_case_settings_have_safe_defaults_and_limits():
    out = c.render_tfvars(c.load(env()), resolve_github=False)
    assert (out["servicenow_mode"], out["max_investigations_per_day"]) == ("off", 20)
    crew = {"CREW_ENABLED": "true", "CREW_ADMIN_EMAILS": "ops@example.com"}
    out = c.render_tfvars(c.load(env(**crew, SERVICENOW_MODE="notes", MAX_INVESTIGATIONS_PER_DAY=500)), resolve_github=False)
    assert (out["servicenow_mode"], out["max_investigations_per_day"]) == ("notes", 500)
    for wrong in (0, 501):
        assert "MAX_INVESTIGATIONS_PER_DAY" in errors_of(env(MAX_INVESTIGATIONS_PER_DAY=wrong))
    assert "SERVICENOW_MODE" in errors_of(env(**crew, SERVICENOW_MODE="resolve"))
    assert "needs CREW_ENABLED=true" in errors_of(env(SERVICENOW_MODE="read"))


def test_no_alert_email_with_the_crew_room_on_is_a_warning_not_an_error():
    crew = {"CREW_ENABLED": "true", "CREW_ADMIN_EMAILS": "ops@example.com"}
    (warning,) = [w for w in c.load(env(**crew)).warnings if "ALERT_EMAILS is empty" in w]
    assert "nobody hears about an alarm or ticket" in warning
    assert not [w for w in c.load(env(**crew, ALERT_EMAILS="ops@example.com")).warnings if "ALERT_EMAILS" in w]
    (warning,) = [w for w in c.load(env()).warnings if "ALERT_EMAILS is empty" in w]
    assert "ticket" not in warning


def test_every_right_of_a_lambda_is_inside_the_permissions_boundary():
    """AWS drops a right the boundary lacks without a word, and only an administrator can change the boundary."""
    def policies(folder):
        text = "\n".join(path.read_text() for path in sorted((c.ROOT / "terraform" / folder).glob("*.tf")))
        return dict(re.findall(r'(?ms)^data "aws_iam_policy_document" "(\w+)" \{\n(.*?)^\}', text)), text

    def actions(text):
        text = re.sub(r'(?m)^\s*variable\s*=\s*"[^"]*"$', "", text)  # the key of a condition looks like an action
        return set(re.findall(r'"([a-z][a-z-]+:[A-Z*][A-Za-z*]*)"', re.sub(r"(?m)#.*$", "", text)))

    boundary = actions(policies("bootstrap")[0]["lambda_boundary"])
    main, text = policies("main")
    blocks = re.findall(r'(?ms)^resource "aws_iam_role" "(\w+)" \{\n(.*?)^\}', text)
    roles = {name for name, body in blocks if "lambda_trust.json" in body}
    assert {"alarm_trigger", "desk", "fixer", "disk", "crew", "usage_guard", "model", "code_reader"} == roles
    shared = actions(re.search(r"case_table_actions = \[.*?\]", text)[0])
    for role in roles:
        wanted = actions(main[role]) | (shared if "local.case_table_actions" in main[role] else set())
        missing = {a for a in wanted if a not in boundary and f"{a.split(':')[0]}:*" not in boundary}
        assert wanted and not missing, f"{role}: {sorted(missing)}"


def test_the_bootstrap_knows_which_optional_parts_are_on():
    cfg = c.load(env(DISK_REMEDIATION_ENABLED="true", FIRST_CONTACT_EMAILS="ops@example.com"))
    tfvars = c.render_bootstrap_tfvars(cfg)
    assert tfvars["disk_remediation_enabled"] is True and tfvars["crew_cdn_enabled"] is False


WEB = c.ROOT / "src/devops_agent_lambdas/crew/web"


@pytest.mark.parametrize("font, owner", [
    ("Inter", "Copyright 2016 The Inter Project Authors (https://github.com/rsms/inter)"),
    ("Silkscreen", "Copyright 2001 The Silkscreen Project Authors (https://github.com/googlefonts/silkscreen)"),
])
def test_the_fonts_come_with_their_licence(font, owner):
    text = (WEB / "fonts" / f"OFL-{font}.txt").read_text()  # in the folder that is copied into lambda.zip
    assert text.startswith(owner + "\n") and "SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007" in text
    assert "PERMISSION & CONDITIONS" in text and text.rstrip().endswith("OTHER DEALINGS IN THE FONT SOFTWARE.")
    assert f"OFL-{font}.txt" in (WEB / "fonts/README.md").read_text() and owner in (c.ROOT / "THIRD_PARTY_NOTICES").read_text()


def test_the_qr_code_names_the_library_it_follows():
    head = (WEB / "qr.js").read_text().split("\nconst ", 1)[0]
    for text in (head, (c.ROOT / "THIRD_PARTY_NOTICES").read_text()):
        flat = " ".join(re.sub(r"(?m)^// ?", "", text).split())
        assert "Copyright (c) Project Nayuki. (MIT License)" in flat
        assert "Permission is hereby granted, free of charge" in flat and 'The Software is provided "as is"' in flat
    assert "no outside code" not in head


def test_the_example_says_what_the_limits_cost_and_protect():
    comments = {}
    for block in EXAMPLE.split("\n\n"):
        lines = []
        for line in block.splitlines():
            if line.startswith("#"):
                lines.append(line.lstrip("# "))
            else:
                comments[line.split("=")[0]], lines = " ".join(lines), []
    assert "about USD 2,400 a month" in comments["MAX_INVESTIGATIONS_PER_DAY"]
    assert "Failed GitHub Actions runs count too" in comments["MAX_INVESTIGATIONS_PER_DAY"]
    assert "public" in comments["CREW_RESERVED_CONCURRENCY"] and "ask AWS for a higher limit" in comments["CREW_RESERVED_CONCURRENCY"]


def test_the_guides_way_to_turn_the_crew_room_off_is_valid():
    part_5 = {"GITHUB_MODE": "app", "GITHUB_REPOS": "", "CREW_ADMIN_EMAILS": "ana@example.com"}
    c.load(env(**part_5, CREW_ENABLED="true"))
    off = {**part_5, "CREW_ENABLED": "false", "SERVICENOW_MODE": "off", "CODE_FIXES_ENABLED": "false", "CREW_CDN_ENABLED": "false"}
    assert "GITHUB_REPOS" in errors_of(env(**off))
    c.load(env(**{**off, "GITHUB_MODE": "off"}))


def test_identity_center_sign_in_is_a_warning_because_the_deploy_role_has_no_rights_for_it():
    idc = {"OPERATOR_AUTH": "idc", "IDC_INSTANCE_ARN": "arn:aws:sso:::instance/ssoins-1234567890abcdef"}
    assert any("OPERATOR_AUTH=idc" in w for w in c.load(env(**idc)).warnings)
    assert not any("OPERATOR_AUTH" in w for w in c.load(env()).warnings)
