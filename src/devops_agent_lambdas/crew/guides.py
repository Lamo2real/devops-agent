"""The two guides that ship with the app, for Help, and the sign-in help cut from them.

scripts/build_lambda.sh copies docs/START-HERE.md and docs/ONBOARDING.md to crew/guide/ and writes what this
file prints, the sign-in help, to crew/web/sign-in-help.md. scripts/package_release.py adds crew/guide/VERSION.
From the source tree, docs/ is read directly.

Only the standard library: the build runs this file with any Python 3.
"""

from __future__ import annotations

import functools
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGED = HERE / "guide"
FILES = ("START-HERE.md", "ONBOARDING.md")
SIGN_IN_HELP = "sign-in-help.md"  # its name under crew/web, and so in the address


@functools.cache
def text(name: str) -> str:
    folder = PACKAGED if PACKAGED.is_dir() else HERE.parents[2] / "docs"
    return (folder / name).read_text(encoding="utf-8")


@functools.cache
def version() -> str:
    """The release this app came with, like v1.3.0."""
    file = PACKAGED / "VERSION"
    return file.read_text(encoding="utf-8").strip() if file.is_file() else "development"


def part_id(title: str) -> str:
    """'12.1 ServiceNow tickets (Preview)' is servicenow-tickets-preview. A part keeps its id when it gets another
    number, or takes longer."""
    name = re.sub(r"^(Part \d+\.|\d+(\.\d+)*)\s+", "", title)
    name = re.sub(r"\s*\([^()]*\bminutes?\b[^()]*\)$", "", name)
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


@functools.cache
def parts() -> dict[str, dict[str, str]]:
    """Every heading of both guides by its id, in order: title, and markdown up to the next heading that is not
    below it."""
    found: dict[str, dict[str, str]] = {}
    for name in FILES:
        lines, headings, fenced = text(name).split("\n"), [], False
        for number, line in enumerate(lines):
            if line.lstrip().startswith("```"):
                fenced = not fenced
            match = None if fenced else re.match(r"(#{2,6}) +(.+?)\s*$", line)  # one # is the guide's own title
            if match:
                headings.append((number, len(match[1]), match[2]))
        for at, (number, level, title) in enumerate(headings):
            end = next((n for n, other, _ in headings[at + 1:] if other <= level), len(lines))
            key = part_id(title)
            if key in found:
                raise ValueError(f"two headings in the guides have the id {key}: rename one")
            found[key] = {"title": title, "markdown": "\n".join(lines[number + 1:end]).strip().removesuffix("---").strip()}
    return found


def sign_in_help() -> str:
    """The 'Sign-in problems' table, without the administrator's commands under it. Anyone may read it."""
    table, admin, _ = parts()["sign-in-problems"]["markdown"].partition("**For the AWS administrator")
    if not admin:
        raise ValueError("START-HERE.md: 'Sign-in problems' must end with '**For the AWS administrator'")
    return table.strip().replace(" (below)", "") + "\n"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(sign_in_help())
