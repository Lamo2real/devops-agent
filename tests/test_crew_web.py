"""Crew room front end: the pure modules (rules, copy, auth) run in Node, and the page
loads every module it uses. Skipped where Node is not installed."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from devops_agent_lambdas.crew import app

WEB = Path(app.__file__).parent / "web"
PURE = ("rules.js", "copy.js", "auth.js", "device.js", "help_rules.js")  # no DOM and no imports, so Node runs them as they are
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


def run_js(tmp_path: Path, code: str) -> None:
    # .mjs copies: every Node version reads them as modules, whatever package.json says.
    for name in PURE:
        (tmp_path / name.replace(".js", ".mjs")).write_text((WEB / name).read_text())
    script = tmp_path / "check.mjs"
    script.write_text('import assert from "node:assert/strict";\n' + code)
    result = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=30, cwd=tmp_path)
    assert result.returncode == 0, result.stderr


def test_the_page_preloads_every_module():
    html = (WEB / "index.html").read_text()
    for path in WEB.glob("*.js"):
        assert f'<link rel="modulepreload" href="/{path.name}">' in html, path.name


def test_pure_modules_touch_no_page():
    for name in PURE:
        js = (WEB / name).read_text()
        assert not re.search(r"\bdocument\.\w|\bwindow\.\w|^import ", js, re.M), name


BOARD = """
import * as rules from "./rules.mjs";
const agent = (id, repos = [], deployedRepos = [], extra = {}) => ({ id, name: id.toUpperCase(), repos, deployedRepos,
  deployedSkills: [], staleSkills: [], skills: [], orders: "", codeReview: true, status: "ready", ...extra });
const wants = (a) => a.repos;
"""


@needs_node
def test_one_agent_per_project_counts_drafts_and_running_agents(tmp_path):
    run_js(tmp_path, BOARD + """
const ann = agent("ann", ["shop"], ["shop"]);
const bob = agent("bob", [], ["blog"]);           // leaving blog, not saved yet
const board = { github: { connected: true }, agents: [ann, bob] };
assert.equal(rules.holderOf(board.agents, "shop", "bob", wants), ann);
assert.equal(rules.holderOf(board.agents, "blog", "ann", wants), bob);
assert.equal(rules.holderOf(board.agents, "shop", "ann", wants), undefined);  // never blocked by itself
assert.equal(rules.refusal(board, "docs", "bob", wants), null);
const taken = rules.refusal(board, "shop", "bob", wants);
assert.equal(taken.stamp, "Taken");
assert.match(taken.message, /shop already has ANN/);
assert.match(rules.refusal(board, "blog", "ann", wants).message, /BOB is still moving away from blog/);
assert.doesNotMatch(taken.message, /drag/i);  // a touch screen has no dragging
// a draft move counts: the map shows ANN on docs before Save changes
const draftWants = (a) => (a.id === "ann" ? ["docs"] : a.repos);
assert.equal(rules.holderOf(board.agents, "docs", "bob", draftWants), ann);
// taken off in this window, never deployed, but still saved: the server refuses to remove the project
const cid = agent("cid", ["api"], []);
const offWants = () => [];
assert.equal(rules.holderOf([cid], "api", "", offWants), cid);
assert.match(rules.refusal({ ...board, agents: [cid] }, "api", "ann", offWants).message, /CID is still moving away from api/);
""")


@needs_node
def test_a_project_that_cannot_be_removed_says_what_to_press(tmp_path):
    run_js(tmp_path, BOARD + """
const ann = agent("ann", ["shop"], ["shop"]);
assert.equal(rules.removeFirst(ann, "shop", wants), "Open ANN, take it off shop and press Save changes. Then you can remove shop.");
assert.equal(rules.removeFirst(ann, "shop", () => []), "ANN is still moving away from shop. Open ANN and press Save changes first.");
""")


@needs_node
def test_without_github_no_project_takes_an_agent(tmp_path):
    run_js(tmp_path, BOARD + """
const board = { github: { connected: false }, agents: [agent("ann")] };
const no = rules.refusal(board, "shop", "ann", wants);
assert.equal(no.message, rules.GITHUB_FIRST);
assert.doesNotMatch(no.message, /try again/i);
""")


@needs_node
def test_changes_compare_the_draft_with_what_runs(tmp_path):
    run_js(tmp_path, BOARD + """
const running = agent("ann", ["shop"], ["shop"], { deployedSkills: ["disk-space"] });
const same = { name: "ANN", repos: ["shop"], skills: ["disk-space"], orders: "", codeReview: true };
assert.equal(rules.changes(running, same).any, false);
const moved = rules.changes(running, { ...same, repos: ["blog"], skills: [] });
assert.deepEqual([moved.addRepos, moved.dropRepos, moved.dropSkills], [["blog"], ["shop"], ["disk-space"]]);
assert.equal(moved.any, true);
assert.equal(rules.changes({ ...running, status: "error" }, same).any, true);  // Try again is always possible
assert.equal(rules.changes(running, { ...same, name: " ANN " }).name, false);
// new standing instructions, for every agent: Save changes brings them too
assert.deepEqual([rules.changes({ ...running, staleOrders: true }, same).updateOrders, rules.changes({ ...running, staleOrders: true }, same).any], [true, true]);
assert.equal(rules.changes(running, same).updateOrders, false);
// GitHub was registered again: there is something to save, unless the project is taken off anyway
assert.deepEqual([rules.changes({ ...running, staleRepos: ["shop"] }, same).againRepos, rules.changes({ ...running, staleRepos: ["shop"] }, same).any], [["shop"], true]);
assert.deepEqual(rules.changes({ ...running, staleRepos: ["shop"] }, { ...same, repos: [] }).againRepos, []);
// a playbook whose text changed since it was saved: Save changes uploads the new version
const behind = { ...running, staleSkills: ["disk-space"] };
assert.deepEqual(rules.changes(behind, same).updateSkills, ["disk-space"]);
assert.equal(rules.changes(behind, same).any, true);
assert.deepEqual(rules.changes(behind, { ...same, skills: [] }).updateSkills, []);  // dropping it is the change
""")


EDITS = BOARD + """
const skills = ["a", "b", "c"].map((name) => ({ name }));
const ann = agent("ann", ["shop"], ["shop"], { skills: ["a"], orders: "Old", revision: 3 });
"""


@needs_node
def test_an_open_edit_follows_what_others_save(tmp_path):
    run_js(tmp_path, EDITS + """
const edit = rules.openEdit(ann, skills);
const draft = edit.draft;
assert.deepEqual(rules.edits(edit), {});
const theirs = { ...ann, orders: "Theirs", skills: ["a", "b"], revision: 4 };
assert.deepEqual(rules.rebase(edit, theirs, skills), { took: ["skills", "orders"], kept: [] });
assert.equal(edit.draft, draft);  // the page's fields write to this object
assert.deepEqual([draft.orders, draft.skills, edit.revision], ["Theirs", ["a", "b"], 4]);
assert.deepEqual(rules.edits(edit), {});  // nothing of theirs looks like an edit of ours
assert.equal(rules.editNews(edit, "ANN"), null);

draft.name = " Anna ";
assert.deepEqual(rules.edits(edit), { name: "Anna" });  // a save sends only this
rules.rebase(edit, { ...theirs, repos: ["blog"], revision: 5 }, skills);
assert.deepEqual([draft.name, draft.repos, rules.edits(edit)], [" Anna ", ["blog"], { name: "Anna" }]);
assert.match(rules.editNews(edit, "ANN").text, /^Someone else changed ANN.*Updated here: project\\.$/);
rules.discard(edit);
assert.deepEqual([draft.name, rules.unsaved(edit), rules.editNews(edit, "ANN")], ["ANN", false, null]);
""")


@needs_node
def test_a_field_both_changed_keeps_what_was_typed_and_says_so(tmp_path):
    run_js(tmp_path, EDITS + """
const edit = rules.openEdit(ann, skills);
edit.draft.orders = "Mine";
edit.draft.skills = ["a", "c"];
const now = { ...ann, orders: "Theirs", skills: ["b"], revision: 4 };
assert.deepEqual(rules.rebase(edit, now, skills).kept, ["orders"]);
assert.equal(edit.draft.orders, "Mine");
assert.deepEqual(edit.draft.skills, ["b", "c"]);  // they dropped a and added b, we added c
const news = rules.editNews(edit, "ANN");
assert.match(news.text, /both changed: special instructions\\. Your version is kept/);
assert.deepEqual(news.theirs, [["special instructions", "Theirs"]]);
rules.rebase(edit, now, skills);  // the next poll brings nothing new and keeps the note
assert.deepEqual(rules.editNews(edit, "ANN"), news);
""")


@needs_node
def test_the_choice_of_other_tools_is_edited_like_the_rest(tmp_path):
    run_js(tmp_path, EDITS + """
assert.deepEqual(rules.changes(ann, { ...ann, name: "ANN", tools: undefined }).addTools, []);  // an agent from before there were tools
const uses = { ...ann, tools: [{ id: "t1", state: "ok" }, { id: "t2", state: "leaving" }] };
const edit = rules.openEdit(uses, skills);
assert.deepEqual([edit.draft.tools, rules.edits(edit)], [["t1"], {}]);
edit.draft.tools = ["t3"];
const c = rules.changes(uses, edit.draft);
assert.deepEqual([c.addTools, c.dropTools, c.againTools, rules.edits(edit)], [["t3"], ["t1"], true, { tools: ["t3"] }]);
rules.rebase(edit, { ...uses, tools: [], revision: 4 }, skills);
assert.deepEqual([edit.draft.tools, rules.editNews(edit, "ANN").theirs], [["t3"], [["other tools", "none"]]]);
""")


@needs_node
def test_our_own_save_coming_back_is_not_someone_elses(tmp_path):
    run_js(tmp_path, EDITS + """
const edit = rules.openEdit(ann, skills);
edit.draft.orders = "First";
edit.sent = rules.edits(edit);
edit.draft.orders = "First and more";  // typed while the save was on its way
assert.deepEqual(rules.rebase(edit, { ...ann, orders: "First", revision: 4 }, skills), { took: [], kept: [] });
assert.deepEqual(rules.edits(edit), { orders: "First and more" });
assert.equal(rules.editNews(edit, "ANN"), null);
// a playbook deleted elsewhere leaves the edit without counting as one
const other = rules.openEdit(ann, skills);
rules.rebase(other, ann, []);
assert.deepEqual([other.draft.skills, rules.unsaved(other)], [[], false]);
""")


SKILLS = """
import * as rules from "./rules.mjs";
const skill = (name, group, extra = {}) => ({ name, group, title: name.replace(/-/g, " "), summary: `About ${name}.`,
  description: `Playbook for ${name}.`, acts: "looks", recommended: false, custom: false, ...extra });
const skills = [
  skill("team-restart-workers", "Your team's playbooks", { custom: true, acts: "suggests" }),
  skill("incident-investigation", "Investigate", { recommended: true, acts: "suggests" }),
  skill("platform-context", "Investigate", { recommended: true }),
  skill("memory-pressure", "Servers and containers", { acts: "suggests", summary: "When memory runs low.",
    description: "Playbook for memory (RAM) running out (OOM kills, exit code 137)." }),
  skill("disk-space", "Servers and containers", { acts: "fixes" }),
  skill("pull-request-review", "Code", { recommended: true }),
];
"""


@needs_node
def test_playbooks_are_grouped_in_board_order_and_filtered_by_every_word(tmp_path):
    run_js(tmp_path, SKILLS + """
const groups = rules.groupSkills(skills);
assert.deepEqual(groups.map((g) => g.group), ["Your team's playbooks", "Investigate", "Servers and containers", "Code"]);
assert.deepEqual(groups[1].skills.map((s) => s.name), ["incident-investigation", "platform-context"]);
assert.deepEqual(rules.filterSkills(skills, "").length, skills.length);
assert.deepEqual(rules.filterSkills(skills, "  MEMORY  low ").map((s) => s.name), ["memory-pressure"]);
assert.deepEqual(rules.filterSkills(skills, "servers disk").map((s) => s.name), ["disk-space"]);  // group words count
assert.deepEqual(rules.filterSkills(skills, "memory disk"), []);
assert.deepEqual(rules.filterSkills(skills, "RAM").map((s) => s.name), ["memory-pressure"]);  // description words count
assert.deepEqual(rules.filterSkills(skills, "oom").map((s) => s.name), ["memory-pressure"]);
""")


@needs_node
def test_use_recommended_adds_the_starting_set_and_keeps_what_was_picked(tmp_path):
    run_js(tmp_path, SKILLS + """
assert.deepEqual(rules.withRecommended([], skills), ["incident-investigation", "platform-context", "pull-request-review"]);
assert.deepEqual(rules.withRecommended(["disk-space", "platform-context"], skills),
  ["disk-space", "platform-context", "incident-investigation", "pull-request-review"]);
""")


@needs_node
def test_setup_warns_about_no_playbooks_and_suggestions_without_code_fixes(tmp_path):
    run_js(tmp_path, SKILLS + """
assert.match(rules.setupWarnings([], skills, true)[0], /only answer questions in chat/);
assert.deepEqual(rules.setupWarnings(["platform-context", "disk-space"], skills, false), []);  // nothing suggests
assert.match(rules.setupWarnings(["memory-pressure"], skills, false)[0], /Code fixes are off.*GitHub issue.*not as pull requests/);
assert.deepEqual(rules.setupWarnings(["memory-pressure"], skills, true), []);
""")


@needs_node
def test_a_playbook_in_use_names_the_agent_that_has_it(tmp_path):
    run_js(tmp_path, BOARD + """
const ann = agent("ann", [], [], { skills: ["team-x"] });
const bob = agent("bob", [], [], { deployedSkills: ["team-y"] });
const pending = agent("new", [], [], { skills: ["team-z"], pending: true });
assert.equal(rules.playbookInUse([ann, bob], "team-x"), "ANN uses this playbook. Turn it off for ANN and press Save changes first.");
assert.match(rules.playbookInUse([ann, bob], "team-y"), /^BOB uses/);  // still running it, though no longer picked
assert.equal(rules.playbookInUse([ann, bob, pending], "team-z"), "");
""")


@needs_node
def test_a_playbook_is_checked_before_it_is_sent(tmp_path):
    run_js(tmp_path, """
import { playbookFields, playbookProblems } from "./rules.mjs";
const fields = playbookFields({ title: "  Restart\\n stuck  workers ", when: "Queue\\tolder", steps: "\\r\\n1. Check.\\r\\n2. Say.\\n ",
  tell: "", acts: "looks" });
assert.deepEqual(fields, { title: "Restart stuck workers", when: "Queue older", steps: "1. Check.\\n2. Say.", tell: "", acts: "looks" });
assert.deepEqual(playbookProblems(fields), {});
const bad = playbookProblems(playbookFields({ title: "!!", when: "", steps: " ", tell: "x".repeat(301), acts: "looks" }));
assert.deepEqual(Object.keys(bad), ["title", "when", "steps", "tell"]);
assert.match(bad.title, /Give it a name/);
assert.match(playbookProblems(playbookFields({ title: "x".repeat(61), when: "w", steps: "s" })).title, /60 characters/);
assert.deepEqual(playbookProblems(playbookFields({ title: "Överfull", when: "w", steps: "s".repeat(4000) })), {});
""")


@needs_node
def test_a_playbook_counts_as_changed_only_when_its_text_is(tmp_path):
    run_js(tmp_path, """
import { playbookChanged } from "./rules.mjs";
const opened = { title: "Stuck workers", when: "Queue old", steps: "Look.", tell: "", acts: "looks" };
assert.equal(playbookChanged({ ...opened, title: "Stuck workers " }, opened), false);
assert.equal(playbookChanged({ ...opened, steps: "Look twice." }, opened), true);
assert.equal(playbookChanged({ ...opened, acts: "suggests" }, opened), true);
""")


@needs_node
def test_the_preview_shows_exactly_what_the_agent_reads(tmp_path):
    from devops_agent_lambdas.crew.skills import playbook_body

    cases = [
        {"title": "Restart stuck workers", "when": "The orders queue is older than 10 minutes",
         "steps": "1. Check the workers.\n2. Say which is stuck.", "tell": "#orders-oncall", "acts": "looks"},
        {"title": 'Överfull "disk"', "when": "Disk alarm", "steps": "Look.", "tell": "", "acts": "suggests"},
    ]
    run_js(tmp_path, f"""
import {{ playbookBody }} from "./rules.mjs";
const cases = {json.dumps(cases)};
const python = {json.dumps([playbook_body(c) for c in cases])};
assert.deepEqual(cases.map(playbookBody), python);
""")


@needs_node
def test_owner_news_promises_only_what_was_set_up(tmp_path):
    run_js(tmp_path, """
import { ownerNews, slackLeft } from "./rules.mjs";
const started = { name: "Ann", agentSpaceId: "s", slackLinks: [], slackOne: false, slackOff: false };
const having = (...ids) => ({ channels: ids.map((id) => ({ id: `slack-${id}`, kind: "slack" })) });
const [none, one, two, both] = [having(), having("C1"), having("C2"), having("C1", "C2")];
const linked = { ...started, slackLinks: [{ channel: "C1", status: "valid" }] };
const waiting = { ...started, slackLinks: [{ channel: "C1", status: "pending-confirmation" }] };
for (const [repo, agent, left] of [
  [one, linked, /^$/], [none, started, /^$/], [null, started, /^$/], [one, null, /^$/],
  [one, { ...started, agentSpaceId: "" }, /^$/],                                  // not started yet
  [{ channels: [{ id: "teams-1", kind: "teams" }] }, started, /^$/],
  [one, started, /isn't linked yet/],                                             // the first link failed
  [both, linked, /isn't linked yet/],
  [both, { ...linked, slackOne: true }, /^$/],                                    // AWS keeps only one
  [two, linked, /channel you took off/],                                          // the move failed
  [none, linked, /channel you took off/],                                         // the removal failed
  [one, waiting, /^$/], [none, waiting, /channel you took off/],
  [one, { ...started, slackLinks: [{ channel: "C1", status: "invalid" }] }, /isn't linked yet/],
  [one, { ...started, slackOff: true }, /^$/],                                    // pressing Save changes would do nothing
]) assert.match(slackLeft(repo, agent), left);
assert.equal(ownerNews("shop", 1, "none", "Ann"), "Saved. Updates about shop go to this channel.");
assert.equal(ownerNews("shop", 2, "linked", "Ann"), "Saved. Updates about shop go to these channels.");
assert.match(ownerNews("shop", 1, "waiting", "Ann"), /once somebody presses Authorize/);
assert.match(ownerNews("shop", 1, "later", "Ann"), /after you next press Save changes on Ann/);
assert.match(ownerNews("shop", 1, "unavailable", "Ann"), /can't post there itself until your admin/);
assert.match(ownerNews("shop", 2, "one-only", "Ann"), /one Slack channel only: Ann posts in the first one/);
assert.match(ownerNews("shop", 1, "failed", "Ann"), /Press Save again/);
assert.equal(ownerNews("shop", 0, "linked", "Ann"), "Saved. Updates about shop go to the channels for every project.");
assert.equal(ownerNews("shop", 0, "none", "Ann", 0), "Saved. Updates about shop go to the alert e-mail.");
""")


@needs_node
def test_a_case_offers_only_what_the_server_accepts(tmp_path):
    run_js(tmp_path, """
import { caseActions, caseMarks, lookOf, placeToChoose, safeLinks, wantsProject, whyOf } from "./rules.mjs";
const can = (c, paused) => { const { take, done, again } = caseActions(c, paused); return [take, done, again]; };
assert.deepEqual(can({ state: "HANDED_OVER" }), [true, true, true]);
assert.deepEqual(can({ state: "HANDED_OVER", takenBy: "a" }), [false, true, true]);
assert.ok(caseActions({ state: "HANDED_OVER", takenBy: "a" }, false, "b").over);          // a colleague has it
assert.ok(!caseActions({ state: "HANDED_OVER", takenBy: "a" }, false, "a").over && !caseActions({ state: "HANDED_OVER", takenBy: "" }, false, "a").over);
for (const state of ["NEW", "INVESTIGATING", "PR_OPEN", "MERGED"]) assert.deepEqual(can({ state }), [false, false, false]);
for (const state of ["FIXED", "SETTLED", "IGNORED"]) assert.deepEqual(can({ state }), [false, false, true]);
assert.deepEqual(can({ state: "JOINED", outcome: "" }), [false, false, false]);           // the case it follows is open
assert.deepEqual(can({ state: "JOINED", outcome: "HANDED_OVER" }), [false, false, true]);
assert.match(caseActions({ state: "FIXED" }, true).againBlocked, /paused/);

const lost = { source: "alarm", state: "HANDED_OVER", reason: "no-project" };
assert.ok(wantsProject(lost) && wantsProject({ ...lost, reason: "lookup-failed" }) && !wantsProject({ ...lost, reason: "other-account" }));
assert.ok(!wantsProject({ ...lost, source: "ticket" }) && !wantsProject({ ...lost, state: "SETTLED" }) && !wantsProject({ ...lost, reason: "needs-human" }));
assert.equal(placeToChoose(lost), "#alarms");
assert.equal(placeToChoose({ ...lost, source: "ticket" }), "#setup/servicenow");
assert.equal(placeToChoose({ ...lost, source: "ticket", reason: "not-on-board" }), "");   // the project has to be added first
const placed = { ...lost, reasonText: "We do not know which project this belongs to.", decidedRepo: "shop" };
assert.equal(placeToChoose(placed), "");
assert.equal(whyOf(placed), "It belongs to shop now. Press Investigate again to have it looked at.");
assert.equal(whyOf({ ...placed, state: "NEW", reasonText: "" }), "The agent starts in a moment.");

const now = new Date(2026, 11, 25, 12, 0).getTime();
const held = { state: "NEW", reasonText: "", holdUntil: now / 1000 + 600 };
assert.match(whyOf(held, now), /^This alarm is muted or held back in CloudWatch\\. The agent looks at 12.10.* if it is still on\\.$/);
assert.equal(whyOf({ ...held, holdUntil: now / 1000 - 1 }, now), "The agent starts in a moment.");
assert.equal(whyOf({ ...held, state: "INVESTIGATING" }, now), "The agent is finding out what is wrong.");

assert.equal(whyOf({ state: "PR_OPEN", reasonText: "Said by the server." }), "Said by the server.");
assert.match(whyOf({ state: "PR_OPEN" }), /merge it/);
assert.match(whyOf({ state: "PR_OPEN", autoMerge: true }), /when your checks pass/);
assert.equal(whyOf({ state: "SOMETHING" }), "");
assert.equal(lookOf("Something new").tone, "working");
assert.deepEqual(caseMarks({ state: "HANDED_OVER", takenBy: "me", firedCount: 3, delivery: "failed" }, "me").map((m) => m.text), ["Went off 3 times", "You have it", "Nobody was reached"]);
assert.deepEqual(caseMarks({ state: "SETTLED", takenBy: "x", firedCount: 1 }), []);
assert.deepEqual(caseMarks({ state: "HANDED_OVER", ticketDelivery: "failed" }), [{ text: "Note on the ticket not sent", bad: true }]);
assert.deepEqual(caseMarks({ state: "HANDED_OVER", ticketDelivery: "ok" }), []);

assert.deepEqual(safeLinks([["a", "https://x.example/1"], ["b", "javascript:alert(1)"], ["c", "http://x.example"], ["d", "https://x.example/ y"], ["e", undefined]]).map(([l]) => l), ["a"]);
assert.deepEqual(safeLinks(null), []);
""")


@needs_node
def test_a_page_of_a_list_replaces_its_own_stretch_only(tmp_path):
    run_js(tmp_path, """
import { inFilter, withPage } from "./rules.mjs";
const list = (ids, next = "") => ({ rows: [...ids].map((id) => ({ id })), next });
const ids = ({ rows, next }) => [rows.map((r) => r.id).join(""), next];
assert.deepEqual(ids(withPage(null, list("ih", "h"))), ["ih", "h"]);
assert.deepEqual(ids(withPage(list("ih", "h"), list("gf", "f"), "h")), ["ihgf", "f"]);         // one more page
assert.deepEqual(ids(withPage(list("ihgf", "f"), list("ed"), "f")), ["ihgfed", ""]);          // the last one
assert.deepEqual(ids(withPage(list("ihgfed"), list("jih", "h"))), ["jihgfed", ""]);           // a new row on top
assert.deepEqual(ids(withPage(list("ihgfed", "d"), list("ihf", "f"))), ["ihfed", "d"]);       // g has left the first page
assert.deepEqual(ids(withPage(list("ihgfed", "d"), list("gd", "d"), "h")), ["ihgd", "d"]);    // e and f have left a later page
assert.deepEqual(ids(withPage(list("cba"), list("ihg", "g"))), ["ihg", "g"]);                 // more is new than fits on a page
assert.deepEqual(ids(withPage(list("cba"), list("", "g"))), ["cba", ""]);                     // a page of finished cases can be empty
assert.deepEqual(ids(withPage(list("ihg"), list("h"))), ["h", ""]);                           // all there is
assert.ok(inFilter("all", "Fixed") && inFilter("done", "Fixed") && inFilter("waiting", "Waiting for you"));
assert.ok(!inFilter("waiting", "Closed") && !inFilter("done", "Working on it") && !inFilter("working", "Closed"));
""")


@needs_node
def test_the_device_and_browser_are_told_apart(tmp_path):
    run_js(tmp_path, """
import { browserOf, desktopApp, deviceOf, megabytes } from "./device.mjs";
const kit = "AppleWebKit/605.1.15 (KHTML, like Gecko)", blink = "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0";
const mac = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X)";
const windows = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", linux = "Mozilla/5.0 (X11; Linux x86_64)";
for (const [ua, device, browser, more] of [
  [`${iphone} ${kit} Version/26.0 Mobile/15E148 Safari/604.1`, "iphone", "safari", { touch: 5, coarse: true }],
  [`${iphone} ${kit} CriOS/148.0.0.0 Mobile/15E148 Safari/604.1`, "iphone", "chrome"],
  [`${iphone} ${kit} FxiOS/140.0 Mobile/15E148 Safari/604.1`, "iphone", "firefox"],
  [`${iphone} ${kit} Version/18.0 EdgiOS/148.0.0.0 Mobile/15E148 Safari/604.1`, "iphone", "edge"],
  [`${mac} ${kit} Version/26.0 Safari/605.1.15`, "ipad", "safari", { touch: 5, coarse: true }],  // an iPad says it is a Mac
  [`${mac} ${kit} Version/26.0 Safari/605.1.15`, "mac", "safari"],
  [`${mac} ${blink} Safari/537.36`, "mac", "chrome"],
  [`${mac} ${blink} Safari/537.36`, "mac", "chrome", { touch: 5 }],  // a Mac with a touch screen
  ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:164.0) Gecko/20100101 Firefox/164.0", "mac", "firefox", { touch: 5 }],
  [`Mozilla/5.0 (Linux; Android 10; K) ${blink} Mobile Safari/537.36`, "android", "chrome", { touch: 5, coarse: true }],
  [`Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/29.0 Chrome/136.0.0.0 Mobile Safari/537.36`, "android", "other"],
  [`${linux} ${blink} Safari/537.36`, "android", "chrome", { touch: 5, coarse: true }],          // asks for the desktop site
  [`${windows} ${blink} Safari/537.36 Edg/148.0.0.0`, "windows", "edge", { touch: 10 }],         // a laptop with a touch screen
  [`${windows.slice(0, -1)}; rv:140.0) Gecko/20100101 Firefox/140.0`, "windows", "firefox"],
  [`Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) ${blink} Safari/537.36`, "chromebook", "chrome"],
  [`${linux} ${blink} Safari/537.36`, "linux", "chrome"],
]) assert.deepEqual([deviceOf({ ua, ...more }), browserOf(ua)], [device, browser], ua);
assert.ok(desktopApp(`${mac} ${kit} CrewRoomApp/1.3.0`) && !desktopApp(`${mac} ${kit}`));
assert.deepEqual([80, 9_300_000, 84_000_000].map(megabytes), ["1 MB", "9 MB", "84 MB"]);
""")


@needs_node
def test_times_come_in_every_form_the_server_uses(tmp_path):
    run_js(tmp_path, """
import { howLong, ms } from "./rules.mjs";
const at = Date.UTC(2026, 11, 23, 8, 0, 0);
for (const same of [at, at / 1000, "2026-12-23T08:00:00Z", "2026-12-23T08:00:00.000+0000", "2026-12-23T09:00:00.000+0100"]) assert.equal(ms(same), at, String(same));
for (const none of [0, "", null, undefined, "soon"]) assert.equal(ms(none), 0);
assert.deepEqual([0.2, 14, 60, 125, 24 * 60, 3 * 24 * 60].map(howLong), ["under a minute", "14 min", "1 h", "2 h 5 min", "1 day", "3 days"]);
""")


@needs_node
def test_a_time_has_its_date_unless_it_is_today(tmp_path):
    run_js(tmp_path, """
import { shortTime } from "./rules.mjs";
const now = new Date(2026, 11, 25, 12, 0).getTime();
assert.doesNotMatch(shortTime(now - 3600e3, now), /25|2026/);
assert.match(shortTime(now - 24 * 3600e3, now), /24.*2026|2026.*24/);
assert.equal(shortTime(now / 1000, now), shortTime(now, now));  // seconds and milliseconds
""")


@needs_node
def test_the_chat_box_says_when_it_is_nearly_full(tmp_path):
    run_js(tmp_path, """
import { roomLeft } from "./rules.mjs";
assert.deepEqual([0, 7500, 7501, 7999, 8000].map((n) => roomLeft("x".repeat(n))), ["", "", "499 characters left", "1 character left", "This is the most for one message."]);
""")


@needs_node
def test_alarms_of_the_check_join_the_list_once(tmp_path):
    run_js(tmp_path, """
import { checkWords, noAgentWords, needsProject, projectChoices } from "./rules.mjs";
const data = { needsProject: [{ arn: "a", why: "Said by the server." }], ignored: [{ arn: "b" }], decided: [{ arn: "c" }],
  lastCheck: { state: "running", unplaced: [{ arn: "a" }, { arn: "b" }, { arn: "c" }, { arn: "d", why: "We do not know." }, { arn: "e", why: "More than one.", candidates: ["x", "y"] }] } };
const found = needsProject(data);   // also while the next check runs, so nothing jumps away
assert.deepEqual(found.map((a) => a.arn), ["a", "d", "e"]);
assert.equal(found[0].why, "Said by the server.");
assert.equal(found[2].why, "More than one.");
assert.deepEqual(needsProject({ needsProject: [], ignored: [], decided: [], lastCheck: null }), []);

assert.match(checkWords(null).text, /not been checked/);
assert.equal(checkWords({ state: "failed" }).tone, "bad");
assert.match(checkWords({ state: "failed" }).text, /Try again\\. If it happens again, ask your admin/);
assert.match(checkWords({ state: "done", total: 0, placed: 0 }).text, /no alarms/);
assert.equal(checkWords({ state: "done", total: 1, placed: 1 }).text, "1 of 1 alarm has a project.");
assert.equal(checkWords({ state: "done", total: 41, placed: 41, ignored: 3 }).text, "41 of 41 alarms have a project. 3 more are left alone.");
assert.equal(checkWords({ state: "done", total: 0, placed: 0, ignored: 2 }).text, "No alarm here needs a project. 2 are left alone.");
const noAgent = [{ name: "shop", count: 2 }, { name: "blog", count: 1 }];
assert.equal(noAgentWords({ state: "done", noAgent }), "3 alarms belong to a project without an agent at work: shop, blog. Start one on Agents.");
assert.equal(noAgentWords({ state: "done", noAgent: noAgent.slice(1) }), "1 alarm belongs to a project without an agent at work: blog. Start one on Agents.");
assert.equal(checkWords({ state: "done", total: 3, placed: 3, noAgent }).tone, "quiet");  // not all is well
assert.ok(!noAgentWords(null) && !noAgentWords({ state: "done", noAgent: [] }) && !noAgentWords({ state: "done" }));
assert.deepEqual(projectChoices(["x", "y"], ["y", "gone"]), { likely: ["y"], others: ["x"] });
""")


@needs_node
def test_a_project_never_shows_more_than_the_admin_allows(tmp_path):
    run_js(tmp_path, """
import { policyAllowed, policyNow } from "./rules.mjs";
assert.equal(policyNow("", "suggest"), "suggest");
assert.equal(policyNow("look", "auto"), "look");
assert.equal(policyNow("auto", "suggest"), "suggest");
assert.deepEqual(["look", "suggest", "auto"].map((p) => policyAllowed(p, "look")), [true, false, false]);
""")


@needs_node
def test_a_colleagues_change_of_the_channels_fits_with_what_is_ticked(tmp_path):
    run_js(tmp_path, """
import { edits, hear, openEdit, rebase, rehear } from "./rules.mjs";
const agent = { name: "Ann", skills: [], orders: "", codeReview: true, repos: ["shop"], tools: [], accounts: [], revision: 1 };
const board = (channels, mentions = {}) => [{ name: "shop", channels: channels.map((id) => ({ id })), mentions }, { name: "blog", channels: [{ id: "b1" }], mentions: {} }];
const ticked = (from, choice, mentions = {}) => { const edit = openEdit(agent, []); hear(edit.draft, board(from, mentions), choice); return edit; };
const later = (edit, repos, now = agent) => { rebase(edit, now, []); rehear(edit.draft, repos); return edits(edit); };

// c2 ticked here, c3 added by a colleague: both stay, also when more boards follow.
let edit = ticked(["c1"], { channels: ["c1", "c2"], mentions: {} });
for (let i = 0; i < 2; i++) assert.deepEqual(later(edit, board(["c1", "c3"])).channels.sort(), ["c1", "c2", "c3"]);
assert.deepEqual(later(edit, board(["c3"])).channels.sort(), ["c2", "c3"]);  // and c1 taken off again by the colleague

// c1 taken off here stays off.
edit = ticked(["c1", "c2"], { channels: ["c2"], mentions: {} });
assert.deepEqual(later(edit, board(["c1", "c2", "c3"])).channels.sort(), ["c2", "c3"]);

// The people to tag, one by one: ours for c1, theirs for c2.
edit = ticked(["c1", "c2"], { channels: ["c1", "c2"], mentions: { c1: "U9" } }, { c1: "U1" });
assert.deepEqual(later(edit, board(["c1", "c2"], { c1: "U1", c2: "U2" })).mentions, { c1: "U9", c2: "U2" });

// The agent works on another project now: its channels are left alone.
edit = ticked(["c1"], { channels: ["c1", "c2"], mentions: {} });
assert.deepEqual(later(edit, board(["c1"]), { ...agent, repos: ["blog"], revision: 2 }), {});

// The board shows what this window saved: nothing is left to save.
edit = ticked(["c1"], { channels: ["c1", "c2"], mentions: { c2: "U2" } });
assert.deepEqual(later(edit, board(["c1", "c2"], { c2: "U2" })), {});
""")


@needs_node
def test_only_changed_channels_are_sent(tmp_path):
    run_js(tmp_path, """
import { channelLine, edits, hear, hearsOf, openEdit } from "./rules.mjs";
const agent = { name: "Ann", skills: [], orders: "", codeReview: true, repos: ["shop"], tools: [], accounts: [], revision: 1 };
const repos = [{ name: "shop", channels: [{ id: "slack-C1" }, { id: "teams-1" }], mentions: { "slack-C1": "U1" } }, { name: "blog", channels: [], mentions: {} }];
const edit = openEdit(agent, []);
assert.deepEqual(hearsOf(edit.draft, repos), { channels: ["slack-C1", "teams-1"], mentions: { "slack-C1": "U1" } });
assert.deepEqual(edits(edit), {});
hear(edit.draft, repos, { channels: ["teams-1"], mentions: {} });
assert.deepEqual(edits(edit), { channels: ["teams-1"], mentions: {} });
hear(edit.draft, repos, { channels: ["slack-C1", "teams-1"], mentions: { "slack-C1": "U1" } });  // ticked again: no change
assert.deepEqual(edits(edit), {});
hear(edit.draft, repos, { channels: ["slack-C1", "teams-1"], mentions: { "slack-C1": "U2" } });
assert.deepEqual(edits(edit).mentions, { "slack-C1": "U2" });
hear(edit.draft, repos);
assert.deepEqual(edits(edit), {});
edit.draft.repos = ["blog"];  // another project has channels of its own
assert.deepEqual(hearsOf(edit.draft, repos), { channels: [], mentions: {} });
const everyone = [{ kind: "slack", name: "#all", confirmedAt: 5 }];
assert.deepEqual(channelLine({ channels: [] }), { missing: true, text: "No channel chosen" });
assert.deepEqual(channelLine({ channels: [] }, everyone), { missing: false, text: "#all, as for every project" });
assert.equal(channelLine({ channels: [{ kind: "slack", confirmedAt: 5 }, { kind: "teams", confirmedAt: 0 }] }, everyone).text, "Slack and Teams, not confirmed");
""")


@needs_node
def test_every_link_slack_gives_is_read_like_the_server_reads_it(tmp_path):
    from test_slack import ADDRESSES, REFUSED
    run_js(tmp_path, f"""
import {{ slackAddress }} from "./rules.mjs";
for (const [text, [channel, team]] of {json.dumps(ADDRESSES)}) assert.deepEqual(slackAddress(text), {{ channel, team, error: "" }}, text);
for (const [text, why] of {json.dumps(REFUSED)}) {{
  const said = slackAddress(text);
  assert.equal(said.channel, "", text);
  assert.ok(said.error.includes(why), text);
}}
""")


@needs_node
def test_the_open_step_is_the_first_that_is_left(tmp_path):
    run_js(tmp_path, """
import { openStep, progress } from "./rules.mjs";
const step = (id, state, optional = false) => ({ id, state, optional });
const path = [step("aws", "done"), step("github", "problem"), step("project", "todo"), step("servicenow", "todo", true)];
assert.equal(openStep(path), "github");
assert.deepEqual(progress(path), { done: 1, total: 3, text: "1 of 3 done" });
assert.equal(openStep([step("aws", "done"), step("servicenow", "todo", true)]), "");  // what is optional never opens by itself
assert.equal(openStep([step("aws", "waiting")]), "aws");
""")


@needs_node
def test_why_github_does_not_work_is_said_as_it_is(tmp_path):
    run_js(tmp_path, """
import { plain } from "./copy.mjs";
const same = (m) => assert.equal(plain(m), m);
same("GitHub is connected with a token. Agents need the GitHub app. Ask your admin to set GITHUB_MODE=app.");
same("AWS cannot see infra-terraform on GitHub. Ask your GitHub owner to add it to the AWS app.");
assert.equal(plain("Pixel could not be deployed: AWS cannot see shop on GitHub. Ask your GitHub owner to add it to the AWS app."),
  "AWS cannot see shop on GitHub. Ask your GitHub owner to add it to the AWS app.");
""")


@needs_node
def test_a_name_that_looks_like_jargon_hides_no_message(tmp_path):
    run_js(tmp_path, """
import { plain } from "./copy.mjs";
for (const [repo, agent] of [["infra-terraform", "arn bot"], ["GITHUB_tools", "Terraform"], ["shop", "Ann"]]) for (const said of [
  `This project is already here as ${repo}. If its name changed on GitHub, remove ${repo} here first, then add new-${repo}.`,
  `${agent} is still linked to the old ${repo}. Move ${agent} off this project first, then add it again.`,
  `${agent} still works on ${repo}. Move ${agent} off this project first.`,
  `An agent was just sent to ${repo}. Move it off this project first.`,
  `${agent} was changed while you were editing. Look over what changed, then save again.`,
  `Who hears about ${repo} was changed while you were editing. Look over what changed, then save again.`,
  `${agent} uses this playbook. Turn it off for ${agent} and press Save changes first.`,
  `Start ${agent} first, then you can chat.`,
  `${repo} is not a project in the crew room. Add it first.`,
  `Check ${repo} was first saved under this name and keeps it. Pick another title.`,
]) assert.equal(plain(said), said);
""")


def test_those_messages_are_what_the_server_says():
    """The page knows them by their words, so a new wording has to be changed on both sides."""
    crew = WEB.parent
    source = re.sub(r'"\s*\n\s*f?"', "", (crew / "app.py").read_text() + (crew / "desk_routes.py").read_text() + (crew / "channel_routes.py").read_text())
    for words in ("Who hears about ", "This project is already here as ", " is still linked to the old ", " still works on ", "An agent was just sent to ", " was changed while you were editing. ",
                  " uses this playbook. Turn it off ", " first, then you can chat.", " is not a project in the crew room. Add it first.", " was first saved under this name and keeps it. "):
        assert words in source, words


def test_every_step_of_setup_has_its_words_and_its_place():
    from devops_agent_lambdas.crew import assistant_places, setup_path
    js = (WEB / "path.js").read_text()
    for name in (*setup_path.PATH, *setup_path.OPTIONAL):
        assert len(re.findall(rf'^  "?{name}"?: ', js, re.M)) == 2, name  # what it says, and what can be pressed
    for file in ("path.js", "connected.js"):  # Help points at these places
        places = re.findall(r'id: `setup-\$\{(\w+)\.id\}`, "data-place": `setup\.\$\{(\w+)\.id\}`', (WEB / file).read_text())
        assert places and all(a == b for a, b in places), file
    for name, line in re.findall(r'^  "?([a-z-]+)"?: \{\s*pic: "[^"]+", line: "([^"]+)"', js, re.M):
        assert assistant_places.PLACES[f"setup.{name}"][0] == f"Setup, {line}" or name == "servicenow", name  # its screen has a shorter name
    assert {k for k in assistant_places.PLACES if k.startswith("setup.")} == {f"setup.{x}" for x in (*setup_path.PATH, *setup_path.OPTIONAL, "steps", "pause", "help")}


@needs_node
def test_setup_says_only_what_is_true(tmp_path):
    run_js(tmp_path, """
import { readyText, sameTest, slackTeam } from "./rules.mjs";
assert.equal(readyText(13, 12), "Your agents look at the alarms of your projects from now on. 12 of 13 alarms have no project yet: your team hears about them, but no agent of yours looks.");
assert.match(readyText(2, 1), /1 of 2 alarms has no project yet/);
assert.equal(readyText(5, 0), "Your agents look at the alarms of your projects from now on. Your team hears about them.");
assert.equal(readyText(), readyText(0, 0));
assert.match(sameTest(6), /another one in 6 minutes/);
assert.match(sameTest(1), /in 1 minute\\./);
assert.match(sameTest(0), /still running/);
assert.ok(slackTeam(" t0123abcd ") && !slackTeam("C0123ABCD") && !slackTeam(""));
""")


def test_a_pasted_link_never_goes_to_the_address_or_the_browser():
    for file in ("guide.js", "channels.js", "path.js", "setup.js", "connected.js"):
        assert not re.search(r"localStorage|sessionStorage|history\.(push|replace)State", (WEB / file).read_text()), file


@needs_node
def test_a_channel_is_named_and_its_tile_promises_only_what_is_proven(tmp_path):
    run_js(tmp_path, """
import * as rules from "./rules.mjs";
const shop = { id: "slack-C1", kind: "slack", name: "#shop", confirmedAt: 5, problem: "", agentPosts: "valid", mentions: { "": "U1", blog: "U2" } };
const ops = { id: "teams-1", kind: "teams", name: "Ops", confirmedAt: 5, problem: "", agentPosts: "off", mentions: {} };
const old = { id: "slack-C0123ABCD", kind: "slack", name: "C0123ABCD", confirmedAt: 5 };
assert.equal(rules.channelLine({ channels: [shop, ops] }).text, "#shop and Teams: Ops");
assert.equal(rules.channelLine({ channels: [old, { ...ops, name: "Teams channel" }] }).text, "Slack and Teams");
assert.equal(rules.channelLine({ channels: [shop, ops, old, { ...shop, name: "#b", confirmedAt: 0 }] }).text, "#shop, Teams: Ops and 2 more, not confirmed");
assert.deepEqual(rules.tileState(shop, true), { bad: false, note: "Messages arrive here. The agent posts its findings here." });
assert.equal(rules.tileState(shop, false).note, "Messages arrive here.");
for (const agentPosts of ["off", "not-registered", "pending-confirmation", "invalid", "one-only"])
  assert.doesNotMatch(rules.tileState({ ...shop, agentPosts }, true).note, /posts its findings here/);
assert.equal(rules.tileState({ ...shop, problem: "Gone." }).bad, true);
assert.equal(rules.tileState({ ...shop, confirmedAt: 0 }).bad, true);
assert.deepEqual(rules.withChannel(["a", "b"], { a: "U1", b: "U2" }, "a", false), { channels: ["b"], mentions: { b: "U2" } });
assert.deepEqual(rules.withChannel(["a"], { a: "U1" }, "b", true), { channels: ["a", "b"], mentions: { a: "U1" } });
assert.equal(rules.defaultsLine([shop, ops], ["slack-C1"]), "Messages go to the channels for every project: #shop.");
assert.equal(rules.defaultsLine([shop], []), "Messages go to the alert e-mail.");
assert.equal(rules.defaultsLine([shop], [], false), "Nobody hears it: no channel is chosen, and no alert e-mail is set.");
assert.match(rules.ownerNews("shop", 0, "none", "Ann", 0, false), /^Saved. Nobody hears about shop now/);
assert.deepEqual(rules.mentionsOf([shop, ops], "blog"), { "slack-C1": "U2" });
""")


def test_the_channel_screens_keep_the_style_of_the_crew_room():
    for name in ("picker.js", "channels.js", "guide.js", "sees.js"):
        js = (WEB / name).read_text()
        texts = re.findall(r'"([^"\n]*)"|`([^`]*)`', js)
        assert not [t for pair in texts for t in pair if re.search(r"[a-z]!(\s|$)", t)], name
        assert "cursor" not in js and "innerHTML" not in js, name


@needs_node
def test_routes_and_history_are_worded(tmp_path):
    run_js(tmp_path, """
import { historyChanges, routeFor, withRoute } from "./rules.mjs";
const routes = [{ kind: "group", sysId: "1", name: "Web", repo: "shop" }, { kind: "service", sysId: "1", name: "Web", repo: "blog" }];
assert.equal(routeFor(withRoute(routes, "group", { sysId: "1", name: "Web" }, "docs"), "group", "1"), "docs");
assert.deepEqual(withRoute(routes, "group", { sysId: "1" }, ""), [routes[1]]);  // the service with the same id stays
const said = (old, now) => historyChanges({ old: typeof old === "string" ? old : JSON.stringify(old), new: typeof now === "string" ? now : JSON.stringify(now) });
assert.deepEqual(said({ policy: "" }, { policy: "look" }), [["What the agent may do", "nothing", "Look and tell only"]]);
assert.deepEqual(said({ channelsConfirmedAt: {} }, { channelsConfirmedAt: { slack: 5, teams: 0 } }), [["Messages arrive", "nothing", "Slack"]]);
assert.deepEqual(said({ on: false, by: "a", at: 1 }, { on: true, by: "b", at: 2 }), []);
assert.deepEqual(said("", ""), []);
assert.deepEqual(said({ state: "done", at: 1, doneAt: null }, { state: "running", at: 2, doneAt: 1 }), []);  // Check my alarms: the title says it
assert.deepEqual(said({ groups: [], enabledAt: null }, { groups: [{ name: "Web" }], enabledAt: 5 }), [["Ticket groups", "nothing", "Web"]]);
assert.deepEqual(said("not json", "{broken"), [["", "not json", "{broken"]]);  // cut-off text is shown as it is
""")


@needs_node
def test_another_aws_account_is_checked_worded_and_announced_once(tmp_path):
    run_js(tmp_path, """
import * as r from "./rules.mjs";
const main = "123456789012";
assert.equal(r.accountProblem({ id: "2109 8765-4321", name: "Production" }, main), null);
assert.deepEqual([["12", "x"], ["1234 5678 9012", "x"], ["210987654321", " "]].map(([id, name]) => r.accountProblem({ id, name }, main).field), ["account", "account", "name"]);
const pixel = (state, more = {}) => ({ id: "a1", name: "Pixel", state, problem: "", started: true, ...more });
const account = (agents, more = {}) => ({ id: "210987654321", name: "Production", state: "connected", seenAt: 5, agents, ...more });
const says = (a) => Object.values(r.accountLine(a));
assert.deepEqual(says(account([pixel("linked")])), ["Alarms reach us", "ok"]);
assert.deepEqual(says(account([])), ["Alarms reach us", "ok"]);
assert.deepEqual(says(account([pixel("waiting-admin")])), ["Waiting for your AWS admin", "wait"]);
assert.deepEqual(says(account([pixel("waiting-admin", { started: false })])), ["Alarms reach us", "ok"]);
assert.deepEqual(says(account([pixel("waiting-admin")], { state: "new", seenAt: 0 })), ["Waits for the first signal", "wait"]);
assert.deepEqual(says(account([pixel("failed")])), ["An agent cannot read it", "warn"]);
assert.deepEqual(says(account([pixel("failed", { chosen: false })])), ["An agent can still read it", "warn"]);
assert.deepEqual(says(account([pixel("linked", { chosen: false })])), ["An agent can still read it", "warn"]);
assert.deepEqual(says(account([pixel("linked", { chosen: true })])), ["Alarms reach us", "ok"]);
assert.deepEqual(says(account([pixel("failed")], { state: "removing" })), ["Not fully removed", "warn"]);
const before = { accounts: [account([pixel("waiting-admin")])] }, now = { accounts: [account([pixel("linked")])] };
assert.deepEqual(r.newLinks(before, now), ["Pixel is linked to Production."]);
assert.deepEqual(r.newLinks(now, now), []);
assert.deepEqual(r.newLinks(null, now), []);
""")


@needs_node
def test_findings_never_become_links(tmp_path):
    """They can quote a ticket that anybody wrote."""
    (tmp_path / "dom.js").write_text("export const h = (tag, attrs, ...kids) => ({ tag, attrs, kids: kids.flat(9) });")
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "markdown.js").write_text((WEB / "markdown.js").read_text())
    run_js(tmp_path, """
globalThis.document = { createTextNode: (text) => text };
const { renderMarkdownLite } = await import("./markdown.js");
const text = "See https://attacker.example/login and [here](https://attacker.example).";
const tags = (options) => JSON.stringify(renderMarkdownLite(text, options)).match(/"tag":"a"/g);
assert.ok(tags());
assert.equal(tags({ links: false }), null);
assert.equal(tags({ links: () => false }), null);
assert.equal(tags({ links: (url) => url.endsWith("/login") }).length, 1);
""")


@needs_node
def test_only_a_project_github_cannot_show_asks_for_its_number(tmp_path):
    hidden = app.not_found("infra-terraform", private_visible=False)
    unseen = app.not_found("infra-terraform", private_visible=True)
    run_js(tmp_path, f"""
import {{ asksForNumber, numberCommand, addByNameHint, noProjectsText }} from "./rules.mjs";
import {{ plain }} from "./copy.mjs";
const refused = (message, status = 400) => ({{ status, message: plain(message) }});
assert.equal(plain({json.dumps(hidden)}), {json.dumps(hidden)});  // a name that looks like jargon stays
assert.equal(asksForNumber(refused({json.dumps(hidden)})), true);
assert.equal(asksForNumber(refused({json.dumps(unseen)})), false);  // the key sees private projects, a number won't help
assert.equal(asksForNumber(refused("a b: repository names use letters, digits, ., - and _")), false);
assert.equal(asksForNumber(refused({json.dumps(hidden)}, 0)), false);
assert.equal(numberCommand("acme-ab", " billing "), "gh api repos/acme-ab/billing --jq .id");
assert.equal(numberCommand("acme-ab", ""), "gh api repos/acme-ab/PROJECT-NAME --jq .id");
assert.match(addByNameHint(true), /^Private projects are listed too/);
assert.doesNotMatch(addByNameHint(null), /private/i);  // the list is still coming
assert.equal(addByNameHint(false), "Private projects are not listed. Type the name.");
assert.match(noProjectsText(false), /public projects/);
assert.doesNotMatch(noProjectsText(true), /public/);
for (const words of [addByNameHint(false, true), noProjectsText(false, true)]) assert.match(words, /GitHub refused the key for code fixes.*put in a new key/);
""")


@needs_node
def test_usage_meters_show_hours_left_or_used_without_a_limit(tmp_path):
    run_js(tmp_path, """
import { meters, resetWords } from "./rules.mjs";
assert.deepEqual(meters(null), []);
assert.deepEqual(meters({ periodEnd: "2027-01-01T00:00:00+00:00" }), []);
const all = meters({
  monthlyAccountSystemLearningHours: { used: 1.2, limit: -1 },
  monthlyAccountInvestigationHours: { used: 19, limit: 20 },
  monthlyAccountOnDemandHours: { used: 3, limit: 20 },
  monthlyAccountEvaluationHours: { used: 10, limit: 10 },
});
assert.deepEqual(all.map((m) => m.label), ["Chat", "Investigations", "Prevention", "Learning"]);
assert.deepEqual(all.map((m) => m.amount), ["17 h left", "1 h left", "0 h left", "1.2 h used"]);
assert.deepEqual(all.map((m) => m.left), [85, 5, 0, null]);
assert.deepEqual(all.map((m) => m.level), ["", "bad", "bad", ""]);
assert.equal(all[3].exact, "1.2 h used, no monthly limit");
assert.doesNotMatch(all[2].about, /changes/);  // AWS counts reviews of changes apart from these hours
assert.equal(resetWords("2027-01-01T00:00:00+00:00"), "Resets 1 Jan");
assert.equal(resetWords(undefined, new Date(2026, 11, 16)), "Resets 1 Jan");
assert.equal(resetWords("not a date"), "");
""")


@needs_node
def test_github_actions_news_says_where_failures_go(tmp_path):
    run_js(tmp_path, BOARD + """
const ann = agent("ann", ["shop"], ["shop"], { webhook: true });
const bob = agent("bob", ["blog"], ["blog"], { webhook: false });
const cid = agent("cid", ["docs"], [], { webhook: true });  // on its way, not started there yet
const board = { github: { actionsHook: true }, agents: [ann, bob, cid] };
assert.equal(rules.actionsLine(board, "shop"), "GitHub Actions failures go to ANN");
assert.equal(rules.actionsLine(board, "blog"), "");
assert.equal(rules.actionsLine(board, "docs"), "");
assert.equal(rules.actionsLine({ ...board, github: { actionsHook: false } }, "shop"), "");  // GitHub sends nothing yet

const now = Date.UTC(2026, 11, 16, 12, 0);
const min = 60000;
assert.deepEqual([10e3, 3 * min, 59 * min, 90 * min, 30 * 60 * min, 72 * 60 * min].map((t) => rules.ago(now - t, now)),
  ["just now", "3 min ago", "59 min ago", "2 h ago", "yesterday", "3 days ago"]);
assert.equal(rules.ago(now + min, now), "just now");  // a clock a little ahead
const never = rules.lastDelivery(null, now);
assert.equal(never.tone, "quiet");
assert.match(never.text, /^Not connected yet/);
assert.deepEqual(rules.lastDelivery({ at: now - 3 * min, alert: null }, now),
  { tone: "good", text: "Connected. GitHub last checked in 3 min ago. No failed runs so far." });
const alert = { at: now - 3 * min, repo: "shop", agent: "Ann", forwarded: true };
assert.deepEqual(rules.lastDelivery({ at: now, alert }, now), { tone: "good", text: "Last alert: 3 min ago, forwarded to Ann." });
const refused = rules.lastDelivery({ at: now, alert: { ...alert, forwarded: false } }, now);
assert.equal(refused.tone, "bad");  // not drawn with the green dot of a delivered alert
assert.match(refused.text, /from shop\\. It couldn't be passed to Ann/);
const kept = (why) => rules.lastDelivery({ at: now, alert: { ...alert, forwarded: false, why } }, now);
assert.match(kept("paused").text, /The agent is paused, so it was not started\\. .*send it again/);
assert.match(kept("daily-limit").text, /limit of investigations/);
assert.equal(kept("paused").tone, "bad");
""")


def server_messages() -> list[str]:
    """Every error text the crew API can send, with placeholders filled in."""
    crew = WEB.parent
    sources = [crew / "app.py", crew / "desk_routes.py", crew / "channel_routes.py", crew / "agents.py", crew / "github.py", crew / "relay.py", crew / "tools.py", crew.parent / "slack.py",
               crew / "jira_routes.py", crew / "account_routes.py", crew.parent / "jira.py"]
    found = []
    for path in sources:
        for text in re.findall(r'(?:HttpError\(\d+,|refuse\(\d+,|Error\()\s*f?"([^"]+)"', path.read_text()):
            text = re.sub(r"\{MAX_\w+\}", "60", text)
            found.append(re.sub(r"\{[^}]*\}", "Ann", text))
    for path in (crew.parent / "mcp.py", crew / "tools.py"):  # messages with a name of their own
        found += re.findall(r'^[A-Z_]+ = "([^"]+ [^"]+)"', path.read_text(), re.M)
    return [m for m in found if m not in ("method not allowed", "not found")]


JARGON = r"repositor|deploy|project\.env|GITHUB_|SLACK_|Terraform|Agent Space|Exception|\bARN\b|numeric id|their id|docs/|skills"


@needs_node
def test_every_server_message_reads_plainly(tmp_path):
    messages = server_messages()
    assert len(messages) > 30  # the scan still finds the API's messages
    run_js(tmp_path, f"""
import {{ plain }} from "./copy.mjs";
const jargon = new RegExp({json.dumps(JARGON)}, "i");
const leaks = {json.dumps(messages)}.map((m) => [m, plain(m)]).filter(([, p]) => jargon.test(p));
assert.deepEqual(leaks, []);
""")


@needs_node
def test_plain_keeps_names_and_hides_aws_codes(tmp_path):
    run_js(tmp_path, """
import { plain } from "./copy.mjs";
assert.equal(plain("Ann could not be deployed: ValidationException: bad"),
  "Ann couldn't be started or changed. Please try again. If it keeps happening, ask your admin.");
for (const said of ["GitHub repository 'shop' (ID: 1) is not accessible to this GitHub App installation",
  "Ann could not be deployed: ValidationException: GitHub repository 'shop' (ID: 1) is not accessible to this GitHub App installation"]) {
  assert.match(plain(said), /^AWS can't see this project on GitHub yet.*Repository access.*press Try again\\.$/);
}
assert.equal(plain("ValidationException: CreateAgentSpace refused"), "Something went wrong on our side. Please try again in a moment.");
assert.equal(plain("deploy failed; see the logs"), "Something went wrong on our side. Please try again in a moment.");
const limit = "ServiceQuotaExceededException: Limit of Agent Spaces reached";
for (const said of [limit, `Ann could not be deployed: ${limit}`]) assert.match(plain(said), /^Your AWS account has reached a limit, so trying again does not help\\./);
assert.equal(plain("project.env does not allow this. An admin can set CODE_FIX_AUTO_MERGE=true there."),
  "Your admin has to change a setting first: CODE_FIX_AUTO_MERGE=true. Please let them know.");
assert.match(plain("No alert e-mail is set. An admin can set ALERT_EMAILS in project.env."), /first: ALERT_EMAILS\\. /);
assert.match(plain("ServiceNow is off. An admin can set SERVICENOW_MODE=read in project.env."), /first: SERVICENOW_MODE=read\\. /);
assert.equal(plain("GitHub could not be reached"), "GitHub didn't answer us. Please try again in a few minutes.");  // the call goes from AWS
assert.match(plain("GitHub's answer could not be read"), /didn't answer as expected/);
assert.match(plain("the GitHub key in the secret has a line break or another character that cannot be sent"), /can't be used.*on one line/);
assert.match(plain("not found on GitHub"), /an organization or a personal account/);
assert.equal(plain("at most 60 repositories"), "You can have up to 60 projects. Remove one to add another.");
assert.equal(plain("Projects can't be linked until your admin connects GitHub."), "Projects can't be linked until your admin connects GitHub.");
assert.equal(plain("Ann could not be deployed: The workspace of this agent was deleted in AWS. Remove this agent here, then add a new one."),
  "The workspace of this agent was deleted in AWS. Remove this agent here, then add a new one.");
assert.match(plain("Ann could not be dismissed: AccessDeniedException: no"), /^Ann couldn't be removed just now\\. .*ask your admin to look in the log/);
assert.equal(plain(""), "");
""")


AUTH = """
import * as auth from "./auth.mjs";
auth.config.region = "eu-north-1";
auth.config.clientId = "client";
const sent = [];
const answer = (status, body) => { globalThis.fetch = async (url, init) => { sent.push({ url, init });
  return { ok: status < 400, json: async () => body }; }; };
const failure = async (fn) => { try { await fn(); } catch (e) { return e; } assert.fail("no error"); };
"""


@needs_node
def test_cognito_errors_become_plain_sentences(tmp_path):
    run_js(tmp_path, AUTH + """
answer(400, { __type: "NotAuthorizedException", message: "Temporary password has expired and must be reset by an administrator." });
assert.match((await failure(() => auth.cognito("InitiateAuth", {}))).message, /invitation has expired/);
answer(400, { __type: "NotAuthorizedException", message: "User password cannot be reset in the current state." });
assert.match((await failure(() => auth.sendResetCode("a@b.c"))).message, /temporary password from your invitation/);
answer(400, { __type: "InvalidPasswordException", message: "Password does not conform to policy: Password must have uppercase characters" });
assert.equal((await failure(() => auth.resetPassword("a@b.c", "1", "x"))).message, "Password must have uppercase characters.");
answer(400, { __type: "InvalidParameterException", message: "Cannot reset password for the user as there is no registered/verified email or phone_number" });
assert.match((await failure(() => auth.sendResetCode("a@b.c"))).message, /Ask your admin to reset it/);
answer(400, { __type: "InvalidParameterException", message: "1 validation error detected: Value at 'password' failed" });
const odd = await failure(() => auth.cognito("InitiateAuth", {}));
assert.equal(odd.message, "That didn't work. Check what you typed and try again.");
assert.equal(odd.type, "InvalidParameterException");
for (const type of ["TooManyFailedAttemptsException", "LimitExceededException"]) {
  answer(400, { __type: type, message: "Attempt limit exceeded" });
  assert.equal((await failure(() => auth.resetPassword("a@b.c", "1", "x"))).message, "Too many tries. Wait an hour, then try once.");
}
answer(400, { __type: "TooManyRequestsException" });
assert.match((await failure(() => auth.cognito("InitiateAuth", {}))).message, /Wait a minute/);
answer(400, { __type: "InternalErrorException" });
assert.match((await failure(() => auth.cognito("InitiateAuth", {}))).message, /sign-in service has a problem/);
globalThis.fetch = async () => ({ ok: false, status: 503, json: async () => { throw new Error("no JSON"); } });
assert.match((await failure(() => auth.cognito("InitiateAuth", {}))).message, /sign-in service has a problem/);
globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
assert.match((await failure(() => auth.cognito("InitiateAuth", {}))).message, /couldn't reach the sign-in service/);
""")


@needs_node
def test_forgotten_password_calls_cognito_with_the_code_and_new_password(tmp_path):
    run_js(tmp_path, AUTH + """
answer(200, { CodeDeliveryDetails: { Destination: "a***@b***" } });
await auth.sendResetCode("ann@example.com");
await auth.resetPassword("ann@example.com", "123456", "A-new-password-1");
assert.equal(sent[0].url, "https://cognito-idp.eu-north-1.amazonaws.com/");
assert.equal(sent[0].init.headers["X-Amz-Target"], "AWSCognitoIdentityProviderService.ForgotPassword");
assert.deepEqual(JSON.parse(sent[0].init.body), { ClientId: "client", Username: "ann@example.com" });
assert.equal(sent[1].init.headers["X-Amz-Target"], "AWSCognitoIdentityProviderService.ConfirmForgotPassword");
assert.deepEqual(JSON.parse(sent[1].init.body),
  { ClientId: "client", Username: "ann@example.com", ConfirmationCode: "123456", Password: "A-new-password-1" });
""")


@needs_node
def test_a_failed_sign_in_step_says_where_it_leaves_the_person(tmp_path):
    run_js(tmp_path, """
import { signInFailure } from "./rules.mjs";
const err = (type, message = "As Cognito said it.") => Object.assign(new Error(message), { type });
for (const step of ["newpw", "mfasetup", "mfa"]) {
  const back = signInFailure(step, err("NotAuthorizedException"));
  assert.equal(back.step, "signin");
  assert.match(back.error, /timed out/);
}
for (const said of ["This account is turned off. Ask your admin.", "Too many tries. Wait a few minutes and try again."]) {
  assert.deepEqual(signInFailure("mfa", err("NotAuthorizedException", said)), { step: "signin", error: said });
}
assert.deepEqual(signInFailure("signin", err("NotAuthorizedException", "That email or password isn't right.")),
  { step: "signin", error: "That email or password isn't right." });
assert.equal(signInFailure("mfa", err("CodeMismatchException", "That code didn't match.")).step, "mfa");
assert.match(signInFailure("reset", err("CodeMismatchException")).error, /newest code we emailed/);
assert.match(signInFailure("reset", err("ExpiredCodeException")).error, /Press Send a new code/);
assert.deepEqual(signInFailure("reset", err("InvalidPasswordException", "Password must have uppercase characters.")),
  { step: "reset", error: "Password must have uppercase characters." });
""")


API = AUTH + """
const store = new Map([["crew.access", "old"], ["crew.refresh", "refresh"]]);
globalThis.sessionStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) };
// The crew API answers from `room` in order; Cognito (the token refresh) from `refresh`.
const reply = (status, body = {}) => ({ ok: status < 400, status, json: async () => body });
const serve = (room, refresh) => { globalThis.fetch = async (url, init) => {
  sent.push({ url, init });
  return url.startsWith("https://cognito-idp.") ? refresh : room.shift(); }; };
"""


@needs_node
def test_an_expired_token_is_refreshed_once_then_the_call_is_made_again(tmp_path):
    run_js(tmp_path, API + """
serve([reply(401), reply(200, { agents: [] })], reply(200, { AuthenticationResult: { AccessToken: "new" } }));
assert.deepEqual(await auth.callApi("GET", "/api/board"), { agents: [] });
const calls = sent.filter((s) => s.url === "/api/board").map((s) => s.init.headers.Authorization);
assert.deepEqual(calls, ["Bearer old", "Bearer new"]);
""")


@needs_node
def test_a_token_that_cannot_be_refreshed_signs_out(tmp_path):
    run_js(tmp_path, API + """
serve([reply(401)], reply(400, { __type: "NotAuthorizedException", message: "Refresh Token has expired" }));
const refused = await failure(() => auth.callApi("GET", "/api/board"));
assert.equal(refused.signedOut, true);
assert.equal(sent.filter((s) => s.url === "/api/board").length, 1);

sent.length = 0;  // refreshed, but the API still says no: no loop
serve([reply(401), reply(401)], reply(200, { AuthenticationResult: { AccessToken: "new" } }));
assert.equal((await failure(() => auth.callApi("GET", "/api/board"))).signedOut, true);
assert.equal(sent.filter((s) => s.url === "/api/board").length, 2);
""")


@needs_node
def test_a_renewal_that_answers_after_sign_out_saves_nothing(tmp_path):
    run_js(tmp_path, API + """
let release;
const late = () => {
  sent.length = 0;
  globalThis.fetch = async (url, init) => { sent.push({ url, init });
    return url.startsWith("https://cognito-idp.") ? new Promise((done) => { release = () => done(reply(200, { AuthenticationResult: { AccessToken: "late" } })); }) : reply(401); };
  const call = failure(() => auth.callApi("GET", "/api/board"));
  return new Promise((ready) => setTimeout(() => ready({ call }), 20));
};
let { call } = await late();
auth.session.clear();
release();
assert.equal((await call).signedOut, true);
assert.equal(auth.session.access, null);
assert.equal(sent.filter((s) => s.url === "/api/board").length, 1);  // not asked again

auth.session.save({ AccessToken: "ann", RefreshToken: "ann-r" }, "ann@example.com");
({ call } = await late());
auth.session.clear();
auth.session.save({ AccessToken: "bo", RefreshToken: "bo-r" }, "bo@example.com");  // the next person
release();
assert.equal((await call).signedOut, true);
assert.deepEqual([auth.session.access, auth.session.refresh, auth.session.email], ["bo", "bo-r", "bo@example.com"]);
assert.equal(sent.filter((s) => s.url === "/api/board").length, 1);
""")


@needs_node
def test_a_sign_in_check_that_fails_for_a_moment_keeps_the_session(tmp_path):
    run_js(tmp_path, API + """
const kept = (e) => {
  assert.deepEqual([e.signedOut, e.status], [false, 0]);
  assert.match(e.message, /couldn't check your sign-in just now/);
};
serve([reply(401)], reply(400, { __type: "TooManyRequestsException", message: "Rate exceeded" }));
kept(await failure(() => auth.callApi("GET", "/api/board")));
globalThis.fetch = async (url) => { if (url.startsWith("https://cognito-idp.")) throw new TypeError("Failed to fetch"); return reply(401); };
kept(await failure(() => auth.callApi("GET", "/api/board")));
""")


@needs_node
def test_tabs_share_one_sign_in(tmp_path):
    run_js(tmp_path, API + """
const heard = [];
const other = new BroadcastChannel("crew.session");
// Waits for what has to happen, however slow the computer is.
const until = async (done) => { for (let i = 0; i < 1000 && !done(); i++) await new Promise((next) => setTimeout(next, 10)); };
let signedIn = true;
const outs = [];
other.onmessage = ({ data }) => { heard.push(data); if (data.what === "ask" && signedIn) other.postMessage({ what: "session", access: "a2", refresh: "r2", email: "ann@example.com" }); };
auth.joinTabs(() => { outs.push(auth.session.access); });
other.postMessage({ what: "ask" });           // a signed-in tab answers a new one
other.postMessage({ what: "session", access: "x", refresh: "x", email: "x" });   // nobody asked for that
await until(() => heard.length);
assert.deepEqual(heard, [{ what: "session", access: "old", refresh: "refresh", email: "" }]);
other.postMessage({ what: "out", refresh: "of somebody else" });
other.postMessage({ what: "out", refresh: "refresh" });
await until(() => outs.length);
assert.deepEqual(outs, ["old"]);              // messages come in order: the two before it changed nothing
auth.session.clear();
await auth.borrowSession(10000);
assert.deepEqual([auth.session.access, auth.session.refresh, auth.session.email], ["a2", "r2", "ann@example.com"]);
auth.session.clear();
signedIn = false;
await auth.borrowSession(20);                 // nobody is signed in: the wait ends by itself
assert.equal(auth.session.access, null);
process.exit(0);
""")


@needs_node
def test_api_failures_say_what_kind_they_are(tmp_path):
    run_js(tmp_path, API + """
serve([reply(504)]);
const slow = await failure(() => auth.callApi("PUT", "/api/agents/a1", { repos: [] }));
assert.equal(slow.slow, true);
assert.equal(JSON.parse(sent[0].init.body).repos.length, 0);
serve([reply(409, { error: "Pixel is still answering" })]);
const refused = await failure(() => auth.callApi("POST", "/api/agents/a1/messages", { text: "hi" }));
assert.deepEqual([refused.status, refused.message, refused.slow], [409, "Pixel is still answering", false]);
serve([reply(500)]);
assert.equal((await failure(() => auth.callApi("GET", "/api/board"))).message, "Request failed (500)");
globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
const offline = await failure(() => auth.callApi("GET", "/api/board"));
assert.match(offline.message, /couldn't reach your Crew Room/);
assert.equal(offline.status, 0);
""")


HELP = 'import * as rules from "./help_rules.mjs";\nimport { HELP_SAYS } from "./copy.mjs";\n'


@needs_node
def test_the_guide_row_that_fits_an_error_is_found_by_its_fixed_words(tmp_path):
    run_js(tmp_path, HELP + """
const rows = [{ see: "*The agent is paused*" }, { see: "*… couldn't get started. Please try again.* on **the agent**" }, { see: "`AccessDenied` in Details" }, { see: "*Try again*" }];
assert.equal(rules.rowFor(rows, "The agent is paused. Resume it first."), rows[0]);
assert.equal(rules.rowFor(rows, "Scout couldn’t get started. Please try again."), rows[1]);  // another kind of apostrophe
assert.equal(rules.rowFor(rows, "AccessDenied: not allowed"), rows[2]);
assert.equal(rules.rowFor(rows, "Try again"), null);  // too short to mean anything
assert.equal(rules.rowFor(rows, "Something else"), null);
""")


@needs_node
def test_an_answer_gives_its_steps_and_the_part_for_the_admin(tmp_path):
    run_js(tmp_path, HELP + """
const text = "Your admin has to fix this.\\n\\n**Copy for your admin**\\n\\n1. Set `A=b`.\\n```\\nmake bootstrap\\n```\\n2. Merge.\\n\\nThen you can go on:\\n\\n1. Open **Setup**. [[go:setup.steps]]\\n2. Press\\n   **Resume**.";
const parts = rules.answerParts(text);
assert.deepEqual(parts.map((p) => Object.keys(p)[0]), ["text", "admin", "text"]);
assert.equal(parts[1].admin, "1. Set `A=b`.\\n```\\nmake bootstrap\\n```\\n2. Merge.");
assert.deepEqual(rules.stepsOf(text), [{ text: "Open Setup.", place: "setup.steps" }, { text: "Press Resume.", place: "" }]);
assert.equal(rules.withoutHalfMarker("Open it. [[go:set"), "Open it. ");
assert.equal(rules.withoutHalfMarker("Open it. [[go:setup]"), "Open it. ");
assert.equal(rules.withoutHalfMarker("Open it. [[go:setup]] now"), "Open it. [[go:setup]] now");
""")


@needs_node
def test_the_guide_is_drawn_for_a_narrow_panel(tmp_path):
    run_js(tmp_path, HELP + """
const blocks = rules.guideBlocks("## Head\\n\\nOne *word* in\\ntwo lines, see [Part 6](#part-6) and [AWS](https://aws.amazon.com).\\n\\n| See | Do |\\n| --- | --- |\\n| *a \\\\| b* | c |\\n\\n> Note.\\n\\n```\\na\\n  b *c*\\n```");
assert.equal(blocks[0].text.trim(), "## Head\\n\\nOne “word” in two lines, see Part 6 and [AWS](https://aws.amazon.com).");
assert.deepEqual(blocks[1], { head: ["See", "Do"], rows: [["“a | b”", "c"]] });
assert.equal(blocks[2].text.trim(), "Note.\\n\\n```\\na\\n  b *c*\\n```");
""")


@needs_node
def test_money_and_limits_are_said_in_time(tmp_path):
    run_js(tmp_path, HELP + """
const budget = (usedUsd) => ({ limitUsd: 5, usedUsd, resetsAt: 1000 });
assert.equal(rules.moneyLeft(budget(3.9), HELP_SAYS), "");
assert.equal(rules.moneyLeft(budget(4), HELP_SAYS), "About 1.00 of 5 USD left today.");
assert.equal(rules.moneyLeft(budget(5), HELP_SAYS), "");
assert.equal(rules.usedUp(budget(5), 999), true);
assert.equal(rules.usedUp(budget(5), 1000), false);  // a new day
assert.equal(rules.usedUp(budget(4.6), 999), false);
assert.equal(rules.usedUp({ ...budget(4.6), full: true }, 999), true);  // the server knows what a question needs
const limits = { pictures: 2, documents: 1, documentBytes: 45, totalBytes: 100 };
const over = (...cards) => rules.overLimits(cards.map(([kind, size]) => ({ kind, size })), limits);
assert.deepEqual(over(["picture", 10], ["picture", 10], ["picture", 10], ["text", 46], ["document", 45], ["document", 1], ["text", 40]), ["", "", "pictures", "size", "", "documents", "together"]);
""")


@needs_node
def test_the_kind_of_a_file_comes_from_what_is_in_it(tmp_path):
    run_js(tmp_path, HELP + """
const bytes = (...parts) => new Uint8Array(parts.flatMap((p) => (typeof p === "string" ? [...p].map((c) => c.charCodeAt(0)) : p)));
const kind = (name, ...parts) => { const k = rules.kindOf(name, "", bytes(...parts)); return k.kind || k.problem; };
const png = bytes(0x89, "PNG"), ole = [0xd0, 0xcf, 0x11, 0xe0];
assert.equal(rules.kindOf("a.txt", "", png).kind, "picture");
assert.equal(kind("a.heic", [0, 0, 0, 24], "ftypheic"), "picture");  // tried; a browser that can't read it says so
assert.equal(kind("a.pdf", "%PDF-1.7"), "document");
assert.equal(kind("a.pdf", "hello"), "unreadable");
assert.equal(kind("a.docx", "PK", [3, 4]), "document");
assert.equal(kind("a.docx", ole), "password");
assert.equal(kind("a.doc", ole), "document");
assert.equal(kind("a.csv", "a,b"), "document");
for (const name of ["app.log", "main.tf", "Makefile", "x.json", "icon.svg"]) assert.equal(kind(name, "text"), "text", name);
for (const name of ["a.zip", "a.xlsm", "a.exe", "a.7z"]) assert.equal(kind(name, "text"), "program", name);
assert.equal(kind("a.txt", "PK", [3, 4]), "program");
assert.equal(kind("run", [0x7f], "ELF"), "program");
assert.equal(rules.textOf(bytes([0xff, 0xfe], [0x68, 0, 0x69, 0])), "hi");
assert.equal(rules.textOf(bytes("a", [0], "b")), null);
assert.equal(rules.textOf(bytes([0xc3, 0x28])), null);
""")


@needs_node
def test_a_likely_password_is_noticed_and_an_ordinary_log_is_not(tmp_path):
    run_js(tmp_path, HELP + """
for (const text of ["password=hunter22", 'api_key: "abcd1234"', "AKIA" + "ABCDEFGHIJKLMNOP", "-----BEGIN RSA PRIVATE KEY-----", "ghp_" + "a".repeat(36), "postgres://app:s3cret@db/x"]) assert.equal(rules.looksSecret(text), true, text);
for (const text of ["password is wrong", "password=null", "password: ****", "token = var.token_from_vault".replace("var.token_from_vault", "${var.token}"), "GET /api/secrets 200", "https://example.com/a@b"]) assert.equal(rules.looksSecret(text), false, text);
""")


def test_the_guide_names_every_main_button_of_setup():
    guide = re.sub(r"\s+", " ", (Path(__file__).parent.parent / "docs" / "START-HERE.md").read_text())
    for label in ("Open AWS to connect GitHub", "Look again", "Choose a project", "Choose its name", "Start agent", "Slack", "Microsoft Teams", "E-mail",
                  "Open Amazon Q in AWS", "It is already connected", "Send a test message", "Yes, it arrived", "Check my alarms", "Start a test case",
                  "Copy a message for them", "Skip for now", "Add another", "Add a project", "Fix this", "Go through the steps again"):
        assert f"**{label}**" in guide, label
        assert any(f'"{label}' in (WEB / name).read_text() for name in ("path.js", "guide.js", "connected.js", "setup.js", "app.js")), label


@needs_node
def test_names_limits_and_agents_that_still_watch(tmp_path):
    run_js(tmp_path, BOARD + """
const named = (...names) => names.map((name) => ({ name }));
assert.equal(rules.freeName("Pixel", []), "Pixel");
assert.equal(rules.freeName("Pixel", named("PIXEL", "Bolt")), "Pixel 2");
assert.equal(rules.freeName("Pixel", named("Pixel", "Pixel 2", "Pixel 4")), "Pixel 3");
assert.equal(rules.usedToday({ used: 3, limit: 20 }), "3 of 20 investigations used today");
assert.equal(rules.usedToday(undefined), "");
const broken = { ...agent("ann", ["shop", "blog"], ["blog"]), error: "Ann could not be deployed: AccessDenied" };
assert.equal(rules.stillWatches(broken), "blog");
assert.equal(rules.stillWatches({ ...broken, deployedRepos: [] }), "");
assert.equal(rules.stillWatches({ ...broken, error: "The workspace of this agent was deleted in AWS. Remove it." }), "");
""")
