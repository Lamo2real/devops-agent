#!/usr/bin/env python3
"""What github_setup.sh sends to GitHub, without undoing what people changed there.

GitHub replaces a ruleset or an environment as a whole, so a second run used to reset the
required approvals. Reads what GitHub has now (or nothing) from stdin:

    github_merge.py ruleset <branch> <required check>
    github_merge.py environment
"""

import json
import sys


def ruleset(current: dict, branch: str, check: str) -> dict:
    rules = {rule["type"]: rule for rule in current.get("rules") or []}
    rules.setdefault("deletion", {"type": "deletion"})
    rules.setdefault("non_fast_forward", {"type": "non_fast_forward"})
    rules.setdefault("pull_request", {"type": "pull_request", "parameters": {
        "required_approving_review_count": 0,
        "dismiss_stale_reviews_on_push": True,
        "require_code_owner_review": False,
        "require_last_push_approval": False,
        "required_review_thread_resolution": False,
    }})
    checks = rules.setdefault("required_status_checks", {"type": "required_status_checks", "parameters": {
        "strict_required_status_checks_policy": False, "required_status_checks": []}})
    required = checks["parameters"]["required_status_checks"]
    if check not in [c["context"] for c in required]:
        required.append({"context": check})
    body = {
        "name": "production-branch",
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": [f"refs/heads/{branch}"], "exclude": []}},
        "rules": list(rules.values()),
    }
    if current.get("bypass_actors"):
        body["bypass_actors"] = current["bypass_actors"]
    return body


def environment(current: dict) -> dict:
    body: dict = {"deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True}}
    for rule in current.get("protection_rules") or []:
        if rule["type"] == "wait_timer":
            body["wait_timer"] = rule["wait_timer"]
        elif rule["type"] == "required_reviewers":
            body["reviewers"] = [{"type": r["type"], "id": r["reviewer"]["id"]} for r in rule["reviewers"]]
            body["prevent_self_review"] = rule.get("prevent_self_review", False)
    return body


if __name__ == "__main__":
    now = json.loads(sys.stdin.read().strip() or "{}")
    print(json.dumps({"ruleset": ruleset, "environment": environment}[sys.argv[1]](now, *sys.argv[2:])))
