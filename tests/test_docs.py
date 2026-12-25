"""The guides as text: what a merge can break without anybody seeing it."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GUIDES = ("README.md", "docs/START-HERE.md", "docs/ONBOARDING.md")


def anchor(heading):
    return re.sub(r"[^\w\- ]", "", heading.lower()).strip().replace(" ", "-")


@pytest.mark.parametrize("name", [*GUIDES, "CLAUDE.md"])
def test_no_table_has_a_row_twice_and_no_heading_is_glued_to_the_text_above(name):
    text = re.sub(r"^ *```.*?^ *```$", "", (ROOT / name).read_text(), flags=re.M | re.S)
    for table in re.findall(r"(?:^ *\|.*\n)+", text, re.M):
        rows = [row for row in table.splitlines() if not re.fullmatch(r"[ |:-]+", row)]
        assert len(rows) == len(set(rows)), [row for row in rows if rows.count(row) > 1]
    assert re.findall(r"[^\n]\n(#{2,5} .*)", text) == []


@pytest.mark.parametrize("name", GUIDES)
def test_every_link_to_a_heading_finds_it(name):
    known = {guide: {anchor(h) for h in re.findall(r"^#{1,5} (.*)", (ROOT / guide).read_text(), re.M)} for guide in GUIDES}
    for path, wanted in re.findall(r"\]\(([\w./-]*)#([\w-]+)\)", (ROOT / name).read_text()):
        guide = str(((ROOT / name).parent / path).resolve().relative_to(ROOT)) if path else name
        assert guide not in known or wanted in known[guide], f"{path}#{wanted}"


def test_the_guide_tests_the_alert_e_mail_with_the_words_of_the_page():
    guide = (ROOT / "docs/START-HERE.md").read_text()
    web = ROOT / "src/devops_agent_lambdas/crew/web"
    part = guide.split("### 11.1 ")[1].split("### 11.2 ")[0]
    states = re.findall(r'"([^"]+)"', re.search(r"export const emailState = .*", (web / "rules.js").read_text())[0])
    seen = re.search(r"\*\*You should see:\*\* \*([^*]+)\*", part)[1]
    assert seen in states and "**No address yet**" in part and "No address yet" in states
    for button in ("For every project", "Send a test e-mail"):
        assert f"**{button}**" in part and f'"{button}"' in (web / "connected.js").read_text() + (web / "channels.js").read_text()


def test_the_guide_says_how_get_the_app_comes_back():
    row = re.search(r"^\| \*\*Get the app\*\* is gone from the browser .*", (ROOT / "docs/START-HERE.md").read_text(), re.M)[0]
    assert "**Not there any more?**" in row
