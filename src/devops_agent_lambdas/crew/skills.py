"""The playbooks an agent can be given: built-in ones from knowledge/skills, and the
ones an operations team writes in the app.

A built-in playbook is a folder knowledge/skills/<name>/SKILL.md whose frontmatter
says, besides `name` and `description` (what AWS DevOps Agent reads):

    title        plain name people see in the app
    summary      one line on what it does for them
    group        where it is listed (one of GROUPS)
    acts         looks     investigates and explains only
                 suggests  also proposes a concrete change (a pull request with code fixes on)
                 fixes     an automatic fix exists (only names in AUTOMATIONS)
    fix          for acts: fixes, what the automatic fix does
    recommended  true: part of the starting set for new agents

A team's playbook is stored as fields (title, when, steps, tell, acts) and rendered
into a SKILL.md here, so AWS gets the same shape either way. Its name is "team-"
plus its title, and no built-in name starts with "team-", so the two never clash.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

ASSET_NAME = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$")  # AWS DevOps Agent skill asset name
DESCRIPTION_MAX = 1024  # AWS DevOps Agent skill asset description
TEAM_GROUP = "Your team's playbooks"
TEAM_PREFIX = "team-"
GROUPS = (TEAM_GROUP, "Investigate", "Servers and containers", "Data and queues", "Delivery",
          "Cost and capacity", "Security", "Code")
ACTS = ("looks", "suggests", "fixes")
TEAM_ACTS = ("looks", "suggests")  # nothing automatic stands behind a team's playbook
# Built-in playbooks backed by automation, and the setting that says it is deployed.
AUTOMATIONS = {"disk-space": "DISK_REMEDIATION"}

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)


class SkillFileError(ValueError):
    pass


def knowledge_dir() -> Path:
    here = Path(__file__).resolve().parent
    packaged = here / "knowledge"  # copied in by scripts/build_lambda.sh
    return packaged if packaged.is_dir() else here.parents[2] / "knowledge"


def frontmatter(text: str) -> dict[str, str]:
    """The `key: value` lines between the leading --- lines."""
    match = _FRONTMATTER.match(text)
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines() if match else []:
        key, sep, value = line.partition(":")
        if sep and key.strip():
            fields[key.strip()] = value.strip()
    return fields


def parse_skill(name: str, text: str) -> dict[str, Any]:
    """A built-in playbook from its SKILL.md. Missing fields get defaults; a wrong
    one raises SkillFileError naming the file."""
    meta = frontmatter(text)
    where = f"knowledge/skills/{name}/SKILL.md"
    group = meta.get("group", "Investigate")
    acts = meta.get("acts", "looks")
    if not ASSET_NAME.match(name) or name.startswith(TEAM_PREFIX):
        raise SkillFileError(f"{where}: name it with a-z, 0-9 and -, at most 64, not starting with {TEAM_PREFIX}")
    if group not in GROUPS[1:]:
        raise SkillFileError(f"{where}: group must be one of {', '.join(GROUPS[1:])}")
    if acts not in ACTS:
        raise SkillFileError(f"{where}: acts must be one of {', '.join(ACTS)}")
    if acts == "fixes" and (name not in AUTOMATIONS or not meta.get("fix")):
        raise SkillFileError(f"{where}: acts: fixes needs an automation in AUTOMATIONS and a fix: line")
    description = meta.get("description") or f"Skill {name}"
    if len(description) > DESCRIPTION_MAX:
        raise SkillFileError(f"{where}: description is longer than {DESCRIPTION_MAX} characters")
    return {
        "name": name,
        "description": description,
        "content": text,
        "title": meta.get("title") or name.replace("-", " ").capitalize(),
        "summary": meta.get("summary") or description,
        "group": group,
        "acts": acts,
        "fix": meta.get("fix", "") if acts == "fixes" else "",
        "recommended": meta.get("recommended") == "true",
        "custom": False,
    }


def available_skills() -> dict[str, dict[str, Any]]:
    """The built-in playbooks, by name."""
    return {path.parent.name: parse_skill(path.parent.name, path.read_text(encoding="utf-8"))
            for path in sorted(knowledge_dir().glob("skills/*/SKILL.md"))}


# --- a team's playbooks -------------------------------------------------------------------

def team_name(title: str) -> str:
    """"Find stuck order workers" -> "team-find-stuck-order-workers"; "" when the title has no letters or digits."""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")
    return (TEAM_PREFIX + slug)[:64].rstrip("-") if slug else ""


def playbook_body(p: dict[str, Any]) -> str:
    """What the agent reads. web/rules.js playbookBody renders the same text for the preview."""
    act = ("When a change would fix the cause, name the exact file, its current value and the new value."
           if p["acts"] == "suggests" else
           "Explain what you found and what a person should do next. Do not propose code changes for this playbook.")
    return "\n".join([
        f"# {p['title']}",
        "",
        "A playbook written by the operations team.",
        "",
        "## When to use it",
        "",
        p["when"],
        "",
        "## What to check and do",
        "",
        p["steps"],
        "",
        "## Who to tell",
        "",
        p["tell"] or "The owner of the affected project, in your findings.",
        "",
        "## Limits",
        "",
        "- You have read access. Do not change, restart or delete anything yourself; say what a person should do.",
        f"- {act}",
        "",
    ])


def team_description(p: dict[str, Any]) -> str:
    """What AWS reads to pick the playbook: one sentence, whatever case and stop were typed."""
    when = p["when"]
    first = when.split(" ", 1)[0]
    if not first.isupper():
        when = when[:1].lower() + when[1:]
    if not when.endswith((".", "!", "?")):
        when += "."
    return f"{p['title']}, a playbook from the operations team. Use it when {when}"[:DESCRIPTION_MAX]


def _quoted(value: str) -> str:
    """A double-quoted YAML scalar, whatever was typed."""
    return json.dumps(value, ensure_ascii=False)


def render_playbook(p: dict[str, Any]) -> str:
    """The SKILL.md uploaded for a team's playbook; its text decides when agents redeploy it."""
    head = [
        "---",
        f"name: {p['name']}",
        f"description: {_quoted(team_description(p))}",
        f"title: {_quoted(p['title'])}",
        f"group: {TEAM_GROUP}",
        f"acts: {p['acts']}",
        "---",
        "",
    ]
    return "\n".join(head) + playbook_body(p)


def team_skill(item: dict[str, Any]) -> dict[str, Any]:
    """A stored team playbook as a catalog entry."""
    return {
        "name": item["name"],
        "description": team_description(item),
        "content": render_playbook(item),
        "title": item["title"],
        "summary": item["when"],
        "group": TEAM_GROUP,
        "acts": item["acts"],
        "fix": "",
        "recommended": False,
        "custom": True,
        **{k: item.get(k, "") for k in ("when", "steps", "tell", "updatedBy", "updatedAt")},
    }


def catalog(builtin: dict[str, dict[str, Any]], team_items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Every playbook, by name, in the order the app lists them (by group, then title)."""
    merged = {**builtin, **{item["name"]: team_skill(item) for item in team_items}}
    listed = sorted(merged.values(), key=lambda s: (GROUPS.index(s["group"]), s["title"].lower()))
    return {s["name"]: s for s in listed}
