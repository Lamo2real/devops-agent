"""The model of an agent, in a real browser. The answers about models are made up from the contract
(tests/fixtures/model_contract.json); everything else is the simulated crew room."""

import copy
import json
import re
import time
from pathlib import Path

import pytest
from playwright.sync_api import expect

from test_crew_room import PROJECT, add_agent, button, fits, start_agent

CONTRACT = json.loads((Path(__file__).parent.parent / "fixtures" / "model_contract.json").read_text())
ON = CONTRACT["routes"][0]["responses"][0]["body"]
NO_RIGHTS = CONTRACT["routes"][0]["responses"][2]["body"]
SAYS = CONTRACT["page"]
AWS = CONTRACT["publicAgent"]["awsChooses"]
SONNET = "eu.anthropic.claude-sonnet-5-5"


def model(id, name, company, figure="other", outfit=0, status="ready", **more):
    code = CONTRACT["codes"]["texts"].get(status, {})
    return {**copy.deepcopy(ON["models"][0]), "id": id, "name": name, "company": company, "figure": figure, "outfit": outfit, "status": status,
            "statusText": code.get("text", ""), "step": code.get("step", ""), "code": status if code else "", "suggested": False, "about": f"A text model from {company}.",
            "price": "low", "mostPerDay": 5, "checkedAt": int(time.time() * 1000), **more}


def several():
    return [
        model(SONNET, "Claude Sonnet 5.5", "Anthropic", "anthropicB", 2, suggested=True, price="unknown", mostPerDay=None, about="A Claude model of middle size."),
        model("eu.anthropic.claude-fable-5-2", "Claude Fable 5.2", "Anthropic", "anthropicB", 4, status="needs-review"),
        model("eu.amazon.nova-pro-v1:0", "Nova Pro", "Amazon", "amazon", 2),
        model("openai.gpt-oss-120b-1:0", "gpt-oss-120b", "OpenAI", "openai", 0, status="unchecked", checkedAt=0),
        model("mistral.magistral-small-2509", "Magistral Small", "Mistral AI", "mistral", 2, status="needs-admin"),
    ]


class Room:
    """What the server says about models, and what the page sent."""

    def __init__(self, page):
        self.page, self.model, self.does, self.sent, self.lines, self.save = page, copy.deepcopy(AWS["model"]), AWS["does"], [], None, None
        self.list = {**copy.deepcopy(ON), "models": several(), "refreshedAt": int(time.time() * 1000)}
        self.setup = None
        page.route("**/api/board", self.board)
        page.route(re.compile(r"/api/models(/\w+)?$"), self.models)
        page.route(re.compile(r"/api/agents(/[0-9a-f]+)?$"), self.agent)
        page.route(re.compile(r"/api/agents/[0-9a-f]+/messages$"), self.messages)

    def dress(self, agent):
        return {**agent, "model": self.model, "does": self.does}

    def board(self, route):
        body = route.fetch().json()
        route.fulfill(json={**body, "models": True, "agents": [self.dress(a) for a in body["agents"]]})

    def models(self, route):
        path = route.request.url.split("/api/")[1]
        if route.request.method == "GET":
            names = [m["company"] for m in self.list["models"]]
            self.list["companies"] = [{"name": n, "count": names.count(n)} for n in dict.fromkeys(names)]
            return route.fulfill(json=self.list)
        self.sent.append((path, route.request.post_data_json))
        if path == "models/refresh":
            self.list["refreshing"] = True
            return route.fulfill(status=202, json={"refreshing": True})
        id = route.request.post_data_json["id"]
        self.set(id, status="checking")
        return route.fulfill(status=202, json={"id": id, "status": "checking"})

    def set(self, id, **more):
        next(m for m in self.list["models"] if m["id"] == id).update(more)

    def use(self, id, **more):
        m = next(m for m in self.list["models"] if m["id"] == id)
        self.model = {**CONTRACT["publicAgent"]["adds"]["model"], **{k: m[k] for k in ("id", "name", "company", "figure", "outfit", "status", "statusText")}, **more}
        self.does = CONTRACT["publicAgent"]["does"]["named"].replace("<name>", m["name"])

    def agent(self, route):
        if route.request.method == "POST":
            answer = route.fetch()
            return route.fulfill(status=answer.status, json=self.dress(answer.json()))
        if route.request.method != "PUT":
            return route.continue_()
        body = route.request.post_data_json
        self.sent.append(("agent", body))
        if self.save:
            return route.fulfill(status=409, json=self.save)
        if body.get("model"):
            self.use(body["model"])
        elif "model" in body:
            self.model, self.does = copy.deepcopy(AWS["model"]), AWS["does"]
        kept = {k: v for k, v in body.items() if k not in ("model", "priceUnknownOk")}
        answer = route.fetch(post_data=json.dumps(kept))
        route.fulfill(status=answer.status, json=self.dress(answer.json()))

    def messages(self, route):
        if self.lines is None:
            return route.continue_()
        if route.request.method == "POST":
            self.sent.append(("message", route.request.post_data_json))
            return route.fulfill(status=202, json={"key": "9-0"})
        route.fulfill(json={"busy": not self.lines[-1]["done"], "messages": self.lines})


@pytest.fixture
def room(page):
    room = Room(page)
    page.reload()
    return room


def section(page):
    return page.get_by_role("region", name="Model", exact=True)


def radio(page, name):
    return section(page).get_by_role("radio", name=name, exact=True)


def card(page, name):
    return section(page).locator(".model-card", has=page.get_by_text(name, exact=True))


def test_without_the_switch_nothing_is_said_about_models(page):
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/models" in r.url else None)
    add_agent(page)
    expect(page.get_by_role("heading", name="What it can do")).to_be_visible()
    assert section(page).count() == 0 and not asked
    assert page.locator(".agent-sprite.character").count() == 0


def test_aws_chooses_comes_first_and_companies_filter_the_rest(page, room):
    add_agent(page)
    expect(radio(page, "AWS chooses")).to_be_checked()
    expect(section(page)).to_contain_text(AWS["does"])
    for text in SAYS["awsCard"][1:]:
        expect(card(page, "AWS chooses")).to_contain_text(text)
    top = page.evaluate("[...document.querySelectorAll('.sheet h3')].map((h) => h.textContent)")
    assert top.index("Model") < top.index("What it can do")
    companies = section(page).get_by_role("group", name="Company")
    expect(companies.get_by_role("button")).to_have_text(["All", "Anthropic", "Amazon", "OpenAI", "Mistral AI"])
    amazon = companies.get_by_role("button", name="Amazon")
    amazon.focus()
    page.keyboard.press("Enter")
    expect(amazon).to_have_attribute("aria-pressed", "true")
    expect(amazon).to_be_focused()
    expect(section(page).get_by_role("radio")).to_have_count(2)
    expect(radio(page, "Nova Pro")).to_be_visible()
    expect(card(page, "Nova Pro")).to_contain_text("At most about 5 USD a day, for all agents together")
    assert fits(page)
    section(page).get_by_text(SAYS["notHere"]).click()
    expect(section(page).locator(".not-here")).to_have_text("Google Gemini AWS does not offer it.")


def test_a_model_is_chosen_with_the_keyboard_and_saved_alone(page, room):
    start_agent(page)
    name = page.locator(".agent-card .nametag")
    place = "el => [el.offsetLeft, el.offsetTop, el.offsetWidth, el.offsetHeight, el.closest('.agent-card').offsetHeight]"
    before = name.evaluate(place)
    radio(page, "AWS chooses").focus()
    page.keyboard.press("ArrowDown")  # Sonnet, whose price nobody knows
    expect(radio(page, "Claude Sonnet 5.5")).to_be_focused()
    page.keyboard.press("ArrowDown")  # Fable needs a review first, so Nova Pro is next
    expect(radio(page, "Nova Pro")).to_be_checked()
    expect(radio(page, "Nova Pro")).to_be_focused()
    expect(card(page, "Nova Pro")).to_contain_text(SAYS["untested"])
    expect(page.locator("#sheet-foot")).to_contain_text("Scout will use Nova Pro")
    button(page, "Save changes").click()
    expect(page.locator("#sheet-foot")).to_contain_text("Nothing to do")
    expect(page.get_by_text(f"Saved. {SAYS['applies']}")).to_be_visible()
    body = room.sent[-1][1]
    assert body == {"model": "eu.amazon.nova-pro-v1:0", "revision": body["revision"]}
    # The figure changed, and nothing around it moved.
    expect(page.locator(".agent-card .agent-sprite.character")).to_have_count(1)
    assert name.evaluate(place) == before
    expect(section(page)).to_contain_text("Nova Pro chats and writes fixes. A person merges them. AWS's agent investigates.")
    # AWS chooses is one press away.
    radio(page, "AWS chooses").check()
    button(page, "Save changes").click()
    expect(page.locator(".agent-card .agent-sprite.character")).to_have_count(0)
    assert room.sent[-1][1]["model"] == ""


def test_an_unknown_price_is_asked_once(page, room):
    start_agent(page)
    ask = section(page).get_by_role("group", name=SAYS["priceAsk"])
    radio(page, "Claude Sonnet 5.5").check()
    expect(ask).to_be_visible()
    expect(page.locator("#sheet-foot")).to_contain_text("Nothing to do")  # not chosen before the answer
    ask.get_by_role("button", name=SAYS["priceNo"]).click()
    expect(radio(page, "AWS chooses")).to_be_checked()
    expect(radio(page, "AWS chooses")).to_be_focused()
    radio(page, "Claude Sonnet 5.5").check()
    ask.get_by_role("button", name=SAYS["priceYes"]).click()
    expect(ask).to_have_count(0)
    expect(radio(page, "Claude Sonnet 5.5")).to_be_checked()
    button(page, "Save changes").click()
    expect(page.locator("#sheet-foot")).to_contain_text("Nothing to do")
    assert room.sent[-1][1]["model"] == SONNET and room.sent[-1][1]["priceUnknownOk"] is True


@pytest.mark.parametrize("press, chosen", [("Save changes", "Nova Pro"), ("Discard your changes to Scout", "AWS chooses")])
def test_an_open_price_question_ends_with_save_and_discard(page, room, press, chosen):
    start_agent(page)
    ask = section(page).get_by_role("group", name=SAYS["priceAsk"])
    radio(page, "Nova Pro").check()
    radio(page, "Claude Sonnet 5.5").check()
    expect(ask).to_be_visible()
    button(page, press).click()
    expect(page.locator("#sheet-foot")).to_contain_text("Nothing to do")
    expect(radio(page, chosen)).to_be_checked()
    expect(ask).to_have_count(0)
    saved = [body["model"] for what, body in room.sent if what == "agent" and "model" in body]
    assert saved == (["eu.amazon.nova-pro-v1:0"] if press == "Save changes" else [])


def test_a_change_can_be_discarded_and_a_refusal_keeps_it(page, room):
    start_agent(page)
    radio(page, "Nova Pro").check()
    button(page, "Discard your changes to Scout").click()
    expect(radio(page, "AWS chooses")).to_be_checked()
    refused = next(r for r in CONTRACT["routes"][3]["responses"] if r["case"] == "no good check in the last 7 days")["body"]
    room.save = refused
    radio(page, "Nova Pro").check()
    button(page, "Save changes").click()
    expect(page.locator("#toasts").get_by_text(refused["error"])).to_be_visible()
    expect(radio(page, "Nova Pro")).to_be_checked()


PROBLEMS = ("needs-permissions", "needs-admin", "needs-form", "needs-review", "ask-aws", "no-tools", "busy", "stopped", "gone", "not-here")


def test_each_problem_has_one_sentence_one_step_and_a_way_on(page, room):
    room.list["models"] = [model(f"x.{status}", f"Model {status}", "Company", status=status) for status in PROBLEMS]
    add_agent(page)
    button(page, "Show all 10 models").click()
    for status in PROBLEMS:
        text, name = CONTRACT["codes"]["texts"][status], f"Model {status}"
        expect(card(page, name)).to_contain_text(text["text"])
        expect(card(page, name)).to_contain_text(text["step"])
        expect(radio(page, name)).to_be_disabled()
        expect(card(page, name).get_by_role("button", name=f"{SAYS['checkAgain']}: {name}")).to_have_count(0 if status in ("gone", "not-here") else 1)
    assert fits(page)


def test_a_check_ends_by_itself_and_then_the_model_can_be_chosen(page, room):
    add_agent(page)
    expect(card(page, "gpt-oss-120b")).to_contain_text(SAYS["status"]["unchecked"])
    expect(radio(page, "gpt-oss-120b")).to_be_disabled()
    button(page, "Check: gpt-oss-120b").focus()
    page.keyboard.press("Enter")
    expect(card(page, "gpt-oss-120b")).to_contain_text(SAYS["status"]["checking"])
    assert room.sent == [("models/check", {"id": "openai.gpt-oss-120b-1:0"})]
    room.set("openai.gpt-oss-120b-1:0", status="ready", checkedAt=int(time.time() * 1000))
    expect(radio(page, "gpt-oss-120b")).to_be_enabled()
    expect(card(page, "gpt-oss-120b")).to_contain_text(SAYS["status"]["ready"])
    expect(page.locator("#say")).to_have_text("gpt-oss-120b: Works")
    page.keyboard.press("Shift+Tab")  # the keyboard is still at this card
    expect(page.locator(".model-card :focus, .model-card:focus")).to_have_count(1)


def test_a_check_goes_on_after_the_section_was_left(page, room):
    add_agent(page)
    button(page, "Check: gpt-oss-120b").click()
    expect(card(page, "gpt-oss-120b")).to_contain_text(SAYS["status"]["checking"])
    page.get_by_role("tab", name="Chat").click()
    expect(section(page)).to_have_count(0)
    page.wait_for_timeout(3000)  # the page asks every 2 seconds, so one turn passes while the section is away
    room.set("openai.gpt-oss-120b-1:0", status="ready", checkedAt=int(time.time() * 1000))
    page.get_by_role("tab", name="What it does").click()
    expect(radio(page, "gpt-oss-120b")).to_be_enabled()
    expect(card(page, "gpt-oss-120b")).to_contain_text(SAYS["status"]["ready"])


def test_two_models_can_be_checked_at_once(page, room):
    room.set("eu.amazon.nova-pro-v1:0", status="unchecked", checkedAt=0)
    held, asked = [], []

    def hold_the_first(route):
        asked.append(route.request.post_data_json["id"])
        if held:
            return route.fallback()
        held.append(route)

    page.route("**/api/models/check", hold_the_first)
    add_agent(page)
    button(page, "Check: gpt-oss-120b").click()
    button(page, "Check: Nova Pro").click()
    expect(card(page, "Nova Pro").locator(".model-state")).to_have_class(re.compile("is-checking"))
    held[0].fallback()
    for name in ("gpt-oss-120b", "Nova Pro"):
        expect(card(page, name).locator(".model-state")).to_have_class(re.compile("is-checking"))
    assert asked == ["openai.gpt-oss-120b-1:0", "eu.amazon.nova-pro-v1:0"]


def test_a_read_that_a_newer_one_replaced_says_nothing(page, room):
    """Two checks at once make two reads at once: the older one still holds the list from before the checks."""
    room.set("eu.amazon.nova-pro-v1:0", status="unchecked", checkedAt=0)
    add_agent(page)
    expect(button(page, "Check: Nova Pro")).to_be_visible()
    page.evaluate("""() => { window.said = []; const el = document.getElementById("say");
        new MutationObserver(() => window.said.push(el.textContent)).observe(el, { childList: true, characterData: true, subtree: true }); }""")
    held = []
    page.route("**/api/models", lambda route: held.append(route))
    for number, name in enumerate(("gpt-oss-120b", "Nova Pro"), 1):
        button(page, f"Check: {name}").click()
        for _ in range(50):
            if len(held) == number:
                break
            page.wait_for_timeout(100)
        assert len(held) == number
    page.unroute("**/api/models")
    held[0].fallback()
    page.wait_for_timeout(500)
    held[1].fallback()
    for name in ("gpt-oss-120b", "Nova Pro"):
        expect(card(page, name).locator(".model-state")).to_have_class(re.compile("is-checking"))
    assert not [text for text in page.evaluate("window.said") if text.startswith(("gpt-oss-120b:", "Nova Pro:"))]


def test_an_old_check_does_not_count(page, room):
    room.set("eu.amazon.nova-pro-v1:0", checkedAt=int(time.time() * 1000) - 8 * 24 * 3600 * 1000)
    add_agent(page)
    expect(button(page, "Check: Nova Pro")).to_be_visible()
    expect(radio(page, "Nova Pro")).to_be_disabled()


def test_an_old_list_is_looked_up_again_by_itself(page, room):
    room.list.update(models=[], refreshedAt=0)
    add_agent(page)
    expect(button(page, "Looking for models…")).to_be_visible()
    assert room.sent == [("models/refresh", {})]
    room.list.update(models=several(), refreshing=False, refreshedAt=int(time.time() * 1000))
    expect(radio(page, "Nova Pro")).to_be_visible()
    assert len(room.sent) == 1


def test_missing_rights_leave_aws_chooses(page, room):
    room.list = copy.deepcopy(NO_RIGHTS)
    add_agent(page)
    expect(section(page)).to_contain_text(NO_RIGHTS["problemText"])
    expect(button(page, SAYS["checkAgain"])).to_be_visible()
    expect(radio(page, "AWS chooses")).to_be_checked()
    assert not room.sent


def test_a_long_list_starts_short(page, room):
    room.list["models"] += [model(f"x.model-{i}", f"Model {i}", "Company") for i in range(6)]
    add_agent(page)
    expect(section(page).get_by_role("radio")).to_have_count(1 + 5)
    button(page, "Show all 11 models").click()
    expect(section(page).get_by_role("radio")).to_have_count(1 + 11)
    expect(radio(page, "Model 0")).to_be_focused()


def test_an_older_route_has_a_card_only_for_the_agent_that_uses_it(page, room):
    older = {**room.list["models"][0], "id": "global.example.older", "name": "Older route", "other": True}
    room.list["models"].append(older)
    add_agent(page)
    expect(radio(page, "Claude Sonnet 5.5")).to_be_visible()
    expect(radio(page, "Older route")).to_have_count(0)
    room.use(older["id"], name="Older route", other=True)
    page.reload()
    button(page, "Scout, ", exact=False).first.click()
    expect(radio(page, "Older route")).to_be_checked()


def test_a_model_that_ends_is_said_in_the_room(page, room):
    room.use(SONNET, legacy=True, legacyAt=1, endsAt=int(time.mktime((time.gmtime().tm_year, 3, 30, 12, 0, 0, 0, 0, 0))) * 1000)
    add_agent(page)
    expect(page.locator(".model-warning")).to_have_text("Claude Sonnet 5.5 stops on 30 March. Choose another model for Scout.")
    room.model.update(status="gone", company="", figure="other", statusText=CONTRACT["codes"]["texts"]["gone"]["text"])
    room.list["models"].pop(0)
    page.reload()
    button(page, "Scout, ", exact=False).first.click()
    expect(page.locator(".model-warning")).to_have_text("Claude Sonnet 5.5 is no longer offered. Choose another model for Scout.")
    expect(radio(page, "Claude Sonnet 5.5")).to_be_checked()
    expect(card(page, "Claude Sonnet 5.5")).to_contain_text("This model is no longer offered.")


def test_the_chat_says_who_wrote_and_offers_aws(page, room):
    start_agent(page)
    working, failed = (r["body"]["messages"] for r in CONTRACT["routes"][5]["responses"])
    room.lines = copy.deepcopy(working)
    page.get_by_role("tab", name="Chat").click()
    expect(page.locator(".dots .doing")).to_have_text("Looking at the metrics")
    room.lines[1].update(text="It is short now.", done=True, doing="")
    expect(page.get_by_text("Written by Claude Sonnet 5.5")).to_be_visible()
    room.lines = [room.lines[0], *copy.deepcopy(failed)]
    page.get_by_role("tab", name="What it does").click()
    page.get_by_role("tab", name="Chat").click()
    expect(page.get_by_text(failed[0]["text"])).to_be_visible()
    expect(page.get_by_text(failed[0]["step"])).to_be_visible()
    assert fits(page)
    button(page, SAYS["useAws"]).click()
    expect(page.get_by_text("Why is the queue so long?")).to_be_visible()
    page.wait_for_function("() => true")
    assert ("message", {"text": "Why is the queue so long?", "aws": True}) in room.sent


def test_a_person_merges_is_said_next_to_that_choice(page, room):
    room.use("eu.amazon.nova-pro-v1:0")
    start_agent(page)
    button(page, f"Change what the agent may do on {PROJECT}").click()
    expect(page.get_by_role("dialog")).to_contain_text(SAYS["merges"])


def test_every_figure_can_be_seen_at_every_size(page):
    """Drawn on the page's own backgrounds: enough dark outline, feet where the orange creature has them, still when asked."""
    page.emulate_media(reduced_motion="reduce")
    wrong = page.evaluate("""async () => {
      const { characterSprite, FIGURES } = await import("/characters.js");
      const { agentSprite } = await import("/sprite.js");
      const bad = [];
      const lum = (r, g, b) => [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }).reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
      const box = document.body.appendChild(document.createElement("div"));
      box.style.cssText = "display:flex;align-items:flex-end;position:absolute;top:200px;left:0";
      for (const size of [28, 32, 44, 72]) for (const figure of FIGURES) for (const outfit of [0, 1, 2, 3, 4]) {
        const el = characterSprite({ figure, outfit, size, motion: "idle roam", seed: "a" });
        const now = agentSprite({ size, seed: "a" });
        box.replaceChildren(el, now);
        const [a, b] = [el.getBoundingClientRect(), now.getBoundingClientRect()];
        const place = `${figure} ${outfit} ${size}`;
        if (Math.abs(a.bottom - b.bottom) > 0.01 || a.width !== b.width) bad.push(`${place}: feet`);
        if (box.getBoundingClientRect().height !== b.height) bad.push(`${place}: takes more room`);
        if ([el, ...el.querySelectorAll("*")].some((x) => getComputedStyle(x).animationName !== "none")) bad.push(`${place}: moves`);
        if (size !== 32) continue;
        const copy = el.cloneNode(true); copy.setAttribute("xmlns", "http://www.w3.org/2000/svg");
        const img = new Image(); img.src = `data:image/svg+xml,${encodeURIComponent(copy.outerHTML)}`; await img.decode();
        const c = new OffscreenCanvas(32, 40).getContext("2d"); c.drawImage(img, 0, 0, 32, 40);
        const px = c.getImageData(0, 0, 32, 40).data;
        let seen = 0, all = 0;
        for (let i = 0; i < px.length; i += 4) if (px[i + 3] > 200) { all++; if (0.93 / (lum(px[i], px[i + 1], px[i + 2]) + 0.05) >= 2) seen++; }
        // Without clothes (0, and 1 with only a propeller) the lemon and the aqua body are light by design; their eyes and dark edge show them.
        if (all < 250 || seen / all < (outfit > 1 ? 0.35 : 0.2)) bad.push(`${place}: ${seen} of ${all} can be seen`);
        if (px.slice(38 * 32 * 4).some((v) => v)) bad.push(`${place}: below the ground`);
      }
      box.remove();
      return bad;
    }""")
    assert wrong == []
