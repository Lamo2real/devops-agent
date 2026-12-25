"""The page's part of choosing a model: its words and figures are those of the contract, and a save sends only the model."""

import json
import re
from pathlib import Path

from test_crew_web import BOARD, WEB, needs_node, run_js

CONTRACT = json.loads((Path(__file__).parent / "fixtures" / "model_contract.json").read_text())


@needs_node
def test_the_words_are_those_of_the_contract(tmp_path):
    run_js(tmp_path, f"""
import {{ MODEL_SAYS as says }} from "./copy.mjs";
const page = {json.dumps(CONTRACT["page"])}, messages = {json.dumps(CONTRACT["messages"])};
assert.deepEqual(says.aws, page.awsCard);
for (const key of ["title", "all", "suggested", "price", "priceAsk", "priceYes", "priceNo", "can", "untested", "merges", "noCode", "status", "check", "checkAgain", "refresh", "notHere", "useAws", "applies"])
  assert.deepEqual(says[key], page[key], key);
assert.equal(says.mostPerDay("<n>"), page.mostPerDay);
assert.equal(says.writtenBy("<name>"), page.writtenBy);
assert.equal(says.ends("<name>", "<30 March>", "<agent>"), messages.boardLegacy);
assert.equal(says.stopped("<name>", "<agent>"), messages.boardStopped);
assert.equal(says.retiring("<name>", "<agents>"), messages.legacy.headlineNoDate);
""")


@needs_node
def test_the_model_is_an_edit_like_any_other(tmp_path):
    run_js(tmp_path, BOARD + """
const ann = agent("ann", ["shop"], ["shop"], { revision: 1, model: { id: "", name: "AWS chooses" } });
const edit = rules.openEdit(ann, []);
assert.equal(rules.unsaved(edit), false);
assert.equal(rules.onlyModel(rules.changes(ann, edit.draft), ann), false);
Object.assign(edit.draft, { model: "eu.a", priceUnknownOk: true });
assert.deepEqual(rules.edits(edit), { model: "eu.a" });
assert.equal(rules.onlyModel(rules.changes(ann, edit.draft), ann), true);
assert.equal(rules.onlyModel(rules.changes({ ...ann, status: "draft" }, edit.draft), { ...ann, status: "draft" }), false);  // it has to start
for (const extra of [{tools: ["one"]}, {accounts: ["one"]}, {channels: []}]) {
  assert.equal(rules.onlyModel(rules.changes(ann, {...edit.draft, ...extra}), ann), false);
}
assert.equal(rules.onlyModel(rules.changes({...ann, staleOrders: true}, edit.draft), ann), false);
edit.draft.orders = "Look twice";
assert.equal(rules.onlyModel(rules.changes(ann, edit.draft), ann), false);
// Someone else chose another one meanwhile: theirs is named, ours is kept.
const { kept } = rules.rebase(edit, { ...ann, revision: 2, model: { id: "eu.b", name: "Model B" } }, []);
assert.deepEqual([kept, edit.draft.model, edit.revision], [["model"], "eu.a", 2]);
assert.deepEqual(rules.editNews(edit, "Ann").theirs, [["model", "Model B"]]);
rules.discard(edit);
assert.equal(edit.draft.model, "eu.b");
// With the switch off an agent says nothing about a model, and nothing looks changed.
const plain = agent("bob", [], [], { revision: 1 });
const other = rules.openEdit(plain, []);
assert.equal(rules.changes(plain, other.draft).any, false);
assert.deepEqual(rules.edits(other), {});
""")


def test_every_figure_of_the_contract_is_drawn():
    js = (WEB / "characters.js").read_text()
    drawn = js[js.index("const DRAWN = {"):js.index("export const FIGURES")]
    assert re.findall(r'"?([\w-]+)"?: \[\w+, [A-Z]+\]', drawn) == CONTRACT["characters"]["figures"]
    assert set(CONTRACT["characters"]["companies"].values()) <= set(CONTRACT["characters"]["figures"])
    assert "style=" not in js  # the page's Content-Security-Policy blocks it


def test_the_section_never_ranks_models():
    """Nothing the page says calls a model better, and the outfits are not explained."""
    for name in ("models.js", "copy.js"):
        text = (WEB / name).read_text()
        said = text if name == "models.js" else text[text.index("MODEL_SAYS"):text.index("// ----", text.index("MODEL_SAYS"))]
        assert not re.search(r"\b(smart\w*|best|expert|student|elegant|professional|helper)\b|!\"", said, re.I), name
