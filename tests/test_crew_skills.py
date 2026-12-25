"""Playbooks: the built-in library in knowledge/skills, and the ones a team writes in the app."""

import pytest

from devops_agent_lambdas.crew import app, skills
from devops_agent_lambdas.crew.skills import SkillFileError, parse_skill
from test_crew import call, d, recruit  # noqa: F401  (d is the fixture)

HEAD = "---\nname: x\ndescription: Playbook for x.\n"


def test_frontmatter_gives_title_summary_group_and_acts():
    skill = parse_skill("queue-x", HEAD + "title: Look into x\nsummary: Finds x.\ngroup: Data and queues\nacts: suggests\n"
                        "recommended: true\n---\n\n# X\n")
    assert {k: skill[k] for k in ("title", "summary", "group", "acts", "fix", "recommended", "custom")} == {
        "title": "Look into x", "summary": "Finds x.", "group": "Data and queues", "acts": "suggests",
        "fix": "", "recommended": True, "custom": False}
    assert skill["description"] == "Playbook for x." and skill["content"].endswith("# X\n")


def test_missing_fields_get_safe_defaults():
    skill = parse_skill("slow-builds", "# No frontmatter at all\n")
    assert (skill["title"], skill["description"], skill["summary"]) == ("Slow builds", "Skill slow-builds", "Skill slow-builds")
    assert (skill["group"], skill["acts"], skill["recommended"]) == ("Investigate", "looks", False)


@pytest.mark.parametrize("extra, name, problem", [
    ("group: Other\n", "x", "group must be one of"),
    ("acts: deletes\n", "x", "acts must be one of"),
    ("acts: fixes\nfix: restarts it\n", "x", "needs an automation"),   # nothing automatic behind x
    ("acts: fixes\n", "disk-space", "needs an automation"),            # automation, but no fix: line
    ("", "team-x", "not starting with team-"),                          # the team's names
    ("", "Bad_Name", "a-z, 0-9"),
    ("description: " + "d" * 1025 + "\n", "x", "longer than 1024"),
])
def test_a_wrong_skill_file_is_named_with_the_problem(extra, name, problem):
    with pytest.raises(SkillFileError, match=problem) as err:
        parse_skill(name, "---\n" + extra + "---\n")
    assert f"knowledge/skills/{name}/SKILL.md" in str(err.value)


def test_every_skill_file_is_valid_for_the_app_and_for_aws():
    """Guards new files in knowledge/skills: parse_skill raises on anything the app or AWS would refuse."""
    found = skills.available_skills()
    assert len(found) >= 17 and {"disk-space", "incident-investigation", "platform-context",
                                 "pull-request-review", "repo-maintenance"} <= set(found)  # deployed agents use these
    for name, skill in found.items():
        fields = skills.frontmatter(skill["content"])
        assert fields["name"] == name, name
        assert {"description", "title", "summary", "group", "acts"} <= set(fields), name
        assert len(skill["title"]) <= 60 and len(skill["summary"]) <= 160, name
        # Plain YAML scalars, so any frontmatter reader agrees with this one.
        for value in fields.values():
            assert ": " not in value and " #" not in value and value[:1] not in "\"'[{&*!|>%@`", (name, value)
    assert {n for n, s in found.items() if s["acts"] == "fixes"} == set(skills.AUTOMATIONS)
    assert sorted(n for n, s in found.items() if s["recommended"]) == [
        "incident-investigation", "platform-context", "pull-request-review"]


def test_new_agents_start_with_the_recommended_playbooks(d):
    agent = recruit()
    assert agent["skills"] == ["incident-investigation", "platform-context", "pull-request-review"]


def test_the_board_lists_every_playbook_by_group_with_what_it_does(d, monkeypatch):
    board = call("GET", "/api/board")[1]
    listed = board["skills"]
    assert [s["name"] for s in listed] == [s["name"] for s in call("GET", "/api/skills")[1]["skills"]]
    groups = [s["group"] for s in listed]
    assert groups == sorted(groups, key=skills.GROUPS.index)
    disk = next(s for s in listed if s["name"] == "disk-space")
    assert (disk["acts"], disk["fix"]) == ("fixes", "grows tagged disks after taking a snapshot")
    assert "content" not in disk and "RAM" in next(s for s in listed if s["name"] == "memory-pressure")["description"]
    assert board["codeFixes"] is False

    monkeypatch.setenv("DISK_REMEDIATION", "false")  # not deployed here: promise no fix
    monkeypatch.setenv("CODE_FIXES", "true")
    board = call("GET", "/api/board")[1]
    disk = next(s for s in board["skills"] if s["name"] == "disk-space")
    assert (disk["acts"], disk["fix"]) == ("suggests", "")
    assert board["codeFixes"] is True


# --- a team's playbooks ---------------------------------------------------------------------

PLAYBOOK = {"title": "Restart stuck workers", "when": "The orders queue is older than 10 minutes",
            "steps": "1. Check the worker tasks.\n2. Say which one is stuck.", "tell": "#orders-oncall", "acts": "looks"}


def write(**changes):
    return call("POST", "/api/skills", {**PLAYBOOK, **changes})


def test_a_team_playbook_is_written_listed_and_rendered(d):
    status, made, _ = write(title="  Restart   stuck workers ", steps="1. Check.\r\n2. Say.")
    assert status == 201
    assert made["name"] == "team-restart-stuck-workers"
    assert (made["title"], made["group"], made["acts"], made["custom"]) == (
        "Restart stuck workers", skills.TEAM_GROUP, "looks", True)
    assert made["summary"] == PLAYBOOK["when"] and made["steps"] == "1. Check.\n2. Say."
    assert made["updatedBy"] == "operator@example.com"
    assert made in call("GET", "/api/board")[1]["skills"]

    stored = d["store"].get("SKILL", made["name"])
    assert stored["createdBy"] == "operator@example.com" and stored["createdAt"] == stored["updatedAt"]
    skill = app.skills()[made["name"]]
    text = skill["content"]
    assert text.startswith('---\nname: team-restart-stuck-workers\ndescription: "Restart stuck workers, a playbook')
    assert skills.frontmatter(text)["acts"] == "looks"
    assert "## When to use it\n\nThe orders queue is older than 10 minutes\n" in text
    assert "## Who to tell\n\n#orders-oncall\n" in text
    assert "Do not propose code changes" in text
    assert skills.ASSET_NAME.match(skill["name"]) and len(skill["description"]) <= skills.DESCRIPTION_MAX


def test_a_title_with_quotes_and_accents_stays_valid_frontmatter(d):
    status, made, _ = write(title='Överfull "disk": #1', tell="", acts="suggests")
    assert status == 201 and made["name"] == "team-overfull-disk-1"
    text = app.skills()[made["name"]]["content"]
    assert 'title: "Överfull \\"disk\\": #1"' in text
    assert "The owner of the affected project" in text and "name the exact file" in text


@pytest.mark.parametrize("changes, message", [
    ({"title": ""}, "title: 1 to 60"),
    ({"title": "x" * 61}, "title: 1 to 60"),
    ({"title": "!!!"}, "title: use at least one letter a-z or a digit"),
    ({"when": " "}, "when: 1 to 300"),
    ({"steps": "x" * 4001}, "steps: 1 to 4000"),
    ({"tell": "x" * 301}, "tell: 0 to 300"),
    ({"acts": "fixes"}, "acts: looks or suggests"),  # no automation stands behind a team playbook
    ({"acts": None}, "acts: looks or suggests"),
])
def test_a_team_playbook_is_validated(d, changes, message):
    status, body, _ = write(**changes)
    assert status == 400 and body["error"].startswith(message)


def test_names_never_clash(d):
    assert write()[0] == 201
    status, body, _ = write(title="restart STUCK workers!")
    assert (status, body["error"]) == (409, "a playbook called Restart stuck workers already exists")
    status, body, _ = write(title="Check database health")  # a built-in one
    assert (status, body["error"]) == (409, "a playbook called Check database health already exists")


def test_titles_in_another_alphabet_are_not_each_others_doubles(d):
    first, second = (write(title=title)[1]["name"] for title in ("One", "Two"))
    new = {"when": "x", "steps": "y", "tell": "", "acts": "looks"}
    assert call("PUT", f"/api/skills/{first}", {**new, "title": "注文"})[0] == 200
    assert call("PUT", f"/api/skills/{second}", {**new, "title": "在庫"})[0] == 200
    status, body, _ = call("PUT", f"/api/skills/{second}", {**new, "title": "注文"})
    assert (status, body["error"]) == (409, "a playbook called 注文 already exists")


def test_a_team_has_at_most_forty_playbooks(d):
    for i in range(app.MAX_PLAYBOOKS):
        assert write(title=f"Playbook {i}")[0] == 201
    status, body, _ = write(title="One too many")
    assert (status, body["error"]) == (409, "at most 40 playbooks of your own")


def test_a_team_playbook_is_edited_but_keeps_its_name(d):
    name = write()[1]["name"]
    status, edited, _ = call("PUT", f"/api/skills/{name}", {**PLAYBOOK, "title": "Unstick workers", "acts": "suggests"})
    assert status == 200 and (edited["name"], edited["title"], edited["acts"]) == (name, "Unstick workers", "suggests")
    status, body, _ = write(title="Restart stuck workers")  # the name is still taken
    assert (status, body["error"]) == (409, "Unstick workers was first saved under this name and keeps it. Pick another title.")
    assert write(title="Other")[0] == 201
    assert call("PUT", f"/api/skills/{name}", {**PLAYBOOK, "title": "Other"})[0] == 409
    assert call("PUT", f"/api/skills/{name}", {**PLAYBOOK, "steps": ""})[0] == 400


def test_built_in_and_unknown_playbooks_cannot_be_changed(d):
    status, body, _ = call("PUT", "/api/skills/disk-space", PLAYBOOK)
    assert status == 409 and "comes with the app" in body["error"]
    assert call("DELETE", "/api/skills/disk-space")[0] == 409
    assert call("PUT", "/api/skills/team-nothing", PLAYBOOK)[0] == 404
    assert call("DELETE", "/api/skills/team-nothing")[0] == 404
    assert call("DELETE", "/api/skills/Not_A_Name")[0] == 404


def test_a_playbook_in_use_is_not_deleted(d):
    name = write()[1]["name"]
    agent = recruit()
    assert call("PUT", f"/api/agents/{agent['id']}", {"skills": [name], "repos": ["devops-agent-demo-app"]})[0] == 200
    status, body, _ = call("DELETE", f"/api/skills/{name}")
    assert (status, body["error"]) == (409, "Pixel uses this playbook. Turn it off for Pixel and press Save changes first.")

    d["store"].set_fields("AGENT", agent["id"], {"skills": []})  # turned off, not saved yet: still deployed
    assert call("DELETE", f"/api/skills/{name}")[0] == 409
    assert call("PUT", f"/api/agents/{agent['id']}", {"skills": []})[0] == 200
    assert call("DELETE", f"/api/skills/{name}")[:2] == (200, {"removed": name})
    assert name not in {s["name"] for s in call("GET", "/api/skills")[1]["skills"]}


def test_editing_a_playbook_marks_its_agents_for_save_and_save_uploads_it(d):
    name = write()[1]["name"]
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"skills": [name], "repos": ["devops-agent-demo-app"]})
    assert call("GET", "/api/board")[1]["agents"][0]["staleSkills"] == []
    uploads = [c for n, c in d["devops"].calls if n == "create_asset" and c["metadata"].get("name") == name]
    assert len(uploads) == 1 and "Check the worker tasks" in uploads[0]["content"]["file"]["body"]["text"]

    call("PUT", f"/api/skills/{name}", {**PLAYBOOK, "steps": "Look at the worker logs first."})
    assert call("GET", "/api/board")[1]["agents"][0]["staleSkills"] == [name]
    assert call("PUT", f"/api/agents/{agent['id']}", {})[0] == 200
    uploads = [c for n, c in d["devops"].calls if n == "create_asset" and c["metadata"].get("name") == name]
    assert len(uploads) == 2 and "worker logs first" in uploads[1]["content"]["file"]["body"]["text"]
    # The old text is retired. After it comes only a look at the project's link.
    assert [n for n in d["devops"].names() if n != "get_association"][-1] == "delete_asset"
    assert call("GET", "/api/board")[1]["agents"][0]["staleSkills"] == []


def test_a_playbook_deleted_under_an_agent_is_dropped_on_its_next_save(d):
    name = write()[1]["name"]
    agent = recruit()
    d["store"].set_fields("AGENT", agent["id"], {"skills": [name, "disk-space"]})  # picked while it was deleted
    d["store"].delete("SKILL", name)
    status, saved, _ = call("PUT", f"/api/agents/{agent['id']}", {"skills": [name, "disk-space"]})
    assert status == 200 and saved["skills"] == ["disk-space"]
    assert call("PUT", f"/api/agents/{agent['id']}", {"skills": [name]})[1]["error"] == f"unknown skills: {name}"


def test_editing_a_playbook_deleted_meanwhile_is_not_found(d, monkeypatch):
    name = write()[1]["name"]
    store = d["store"]
    real = store.get
    monkeypatch.setattr(store, "get", lambda pk, sk: (item := real(pk, sk)) and (store.delete(pk, sk) or item))
    status, body, _ = call("PUT", f"/api/skills/{name}", PLAYBOOK)
    assert (status, body["error"]) == (404, "no such playbook")


def test_the_description_reads_as_one_sentence():
    assert skills.team_description({"title": "Find stuck workers", "when": "The orders queue is older than 10 minutes"}) == (
        "Find stuck workers, a playbook from the operations team. Use it when the orders queue is older than 10 minutes.")
    assert skills.team_description({"title": "Q", "when": "SQS age is high."}).endswith("Use it when SQS age is high.")


def test_agents_deployed_before_hashes_count_as_stale(d):
    agent = recruit()
    call("PUT", f"/api/agents/{agent['id']}", {"skills": ["repo-maintenance"], "repos": ["devops-agent-demo-app"]})
    record = d["store"].get("AGENT", agent["id"])
    record["applied"]["skills"] = {"repo-maintenance": "asset-old"}
    d["store"].set_fields("AGENT", agent["id"], {"applied": record["applied"]})
    assert call("GET", "/api/board")[1]["agents"][0]["staleSkills"] == ["repo-maintenance"]
