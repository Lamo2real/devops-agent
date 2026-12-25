"""The crew room in a real browser, against the simulated AWS (scripts/crew_dev.py).

These cover what the other tests cannot see: that a button can really be pressed, that
the keyboard is enough, and that nothing sticks out on a phone. Run: make test-browser
"""

import pytest
from playwright.sync_api import Error as PlaywrightError, expect

PROJECT = "orders-service"


def button(page, name, exact=True):
    return page.get_by_role("button", name=name, exact=exact)


def fits(page) -> bool:
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def add_agent(page, name="Scout"):
    button(page, "Add an agent").first.click()
    page.keyboard.type(name)
    page.keyboard.press("Enter")
    expect(button(page, f"{name}, ", exact=False)).to_be_visible()


def add_project(page, name=PROJECT):
    button(page, "Add a project").first.click()
    button(page, f"Add {name}").click()
    expect(page.get_by_role("article", name=f"Project {name}")).to_be_attached()
    button(page, "Done").click()


def start_agent(page):
    """Add, assign and start an agent without waiting for any message to go away."""
    add_agent(page)
    add_project(page)
    button(page, "Scout, ", exact=False).first.click()
    button(page, "Send Scout here").click()
    button(page, "Start agent").click()
    expect(page.get_by_text("Scout is ready to help", exact=False)).to_be_visible(timeout=15000)  # the start runs in the background, slower on a busy machine


def test_an_agent_can_be_started_and_answers(page):
    start_agent(page)
    assert fits(page)
    page.get_by_role("tab", name="Chat").click()
    page.get_by_role("textbox", name="Scout", exact=False).last.fill("What needs attention?")
    button(page, "Send to Scout").click()
    expect(page.get_by_text("What needs attention?")).to_be_visible()
    expect(button(page, "Send to Scout")).to_be_visible(timeout=15000)
    assert fits(page)


def test_dialogs_fit_and_close_with_escape(page):
    for opener in ("Add a project", "Connect GitHub Actions"):
        button(page, opener).first.click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_in_viewport(ratio=1)  # all of it, not just a part
        assert fits(page)
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(button(page, opener).first).to_be_focused()


def test_the_keyboard_is_enough(page):
    add_agent(page)
    add_project(page)
    card = button(page, "Scout, ", exact=False).first
    card.focus()
    page.keyboard.press("Enter")
    for name in ("Send Scout here", "Start agent"):
        button(page, name).focus()
        page.keyboard.press("Enter")
    expect(page.get_by_text("Scout is ready to help", exact=False)).to_be_visible()


def test_a_removed_project_can_be_undone(page):
    add_project(page)
    button(page, f"Remove {PROJECT}").click()
    project = page.get_by_role("article", name=f"Project {PROJECT}")
    expect(project).to_have_count(0)
    button(page, "Undo").click()
    expect(project).to_be_visible()


# --- working next to someone else, and never losing what was typed -------------------------

QUICK_POLLS = "const every = window.setInterval; window.setInterval = (run, ms, ...rest) => every(run, ms === 20000 ? 400 : ms, ...rest);"


def poll_quickly(page):
    """The board refreshes every 20 seconds; these tests can't wait that long."""
    page.add_init_script(QUICK_POLLS)
    page.reload()


def wait_for_polls(page, count=2):
    for _ in range(count):
        with page.expect_response("**/api/board"):
            pass
    page.wait_for_timeout(50)  # the answer is drawn


def api(page, method, path, data=None):
    """What someone else does, in a browser of their own."""
    answer = page.request.fetch(page.url.rstrip("/") + path, method=method, data=data)
    assert answer.ok, answer.text()
    return answer.json()


def agent_id(page, name="Scout"):
    return next(a["id"] for a in api(page, "GET", "/api/board")["agents"] if a["name"] == name)


def card(page, name="Scout"):
    return page.locator(".agent-card", has_text=name)


def instructions(page):
    return page.get_by_role("textbox", name="Special instructions")


def test_someone_elses_save_shows_up_and_is_not_undone(page):
    poll_quickly(page)
    add_agent(page)
    add_project(page)
    path = f"/api/agents/{agent_id(page)}"
    api(page, "PUT", path, {"orders": "Theirs"})
    expect(instructions(page)).to_have_value("Theirs")
    expect(page.get_by_text("All saved. Nothing to do.")).to_be_visible()
    # Ours on top of theirs: only the field we changed is sent.
    page.get_by_role("checkbox", name="Check every change").uncheck()
    api(page, "PUT", path, {"orders": "Theirs again"})
    expect(instructions(page)).to_have_value("Theirs again")
    expect(page.locator("#edit-news")).to_contain_text("Updated here: special instructions")
    with page.expect_request(lambda r: r.method == "PUT") as sent:
        button(page, "Save changes").click()
    assert set(sent.value.post_data_json) == {"codeReview", "revision"}
    expect(page.get_by_text("Scout is ready to help", exact=False)).to_be_visible()
    assert api(page, "GET", "/api/board")["agents"][0]["orders"] == "Theirs again"
    expect(page.locator("#edit-news")).to_have_count(0)


def test_an_outdated_save_is_refused_and_keeps_the_typed_text(page):
    add_agent(page)
    instructions(page).fill("Mine")
    api(page, "PUT", f"/api/agents/{agent_id(page)}", {"orders": "Theirs", "codeReview": False})
    button(page, "Start agent").click()
    expect(page.get_by_text("Scout was changed while you were editing", exact=False)).to_be_visible()
    news = page.locator("#edit-news")
    expect(news).to_contain_text("both changed: special instructions")
    news.get_by_text("See their version").click()
    expect(news.get_by_text("special instructions: Theirs")).to_be_visible()
    expect(instructions(page)).to_have_value("Mine")
    expect(page.get_by_role("checkbox", name="Check every change")).not_to_be_checked()
    button(page, "Save changes").click()
    expect(page.get_by_text("Scout is ready to help", exact=False)).to_be_visible()
    assert api(page, "GET", "/api/board")["agents"][0]["orders"] == "Mine"


def test_a_change_on_both_sides_is_said_before_saving(page):
    poll_quickly(page)
    add_agent(page)
    instructions(page).fill("Mine")
    api(page, "PUT", f"/api/agents/{agent_id(page)}", {"orders": "Theirs"})
    expect(page.get_by_text("See the note at the top of What it does", exact=False)).to_have_count(1)
    expect(page.locator("#edit-news")).to_contain_text("both changed: special instructions")
    expect(instructions(page)).to_have_value("Mine")
    wait_for_polls(page)
    expect(page.get_by_text("See the note at the top of What it does", exact=False)).to_have_count(1)  # said once


def test_typed_instructions_wait_until_they_are_saved_or_discarded(page):
    add_agent(page)
    instructions(page).fill("Look after the checkout")
    sheet = page.locator(".sheet").bounding_box()
    assert sheet["x"] + sheet["width"] < page.viewport_size["width"]  # Save, Discard and Remove fit
    add_agent(page, "Ranger")
    expect(instructions(page)).to_have_value("")
    expect(card(page)).to_contain_text("Unsaved")
    card(page).click()
    expect(instructions(page)).to_have_value("Look after the checkout")
    button(page, "Close Scout").click()
    card(page).click()
    expect(instructions(page)).to_have_value("Look after the checkout")
    button(page, "Discard your changes to Scout").click()
    expect(instructions(page)).to_have_value("")
    button(page, "Undo").click()
    expect(instructions(page)).to_have_value("Look after the checkout")


def test_a_half_written_message_stays_with_its_agent(page):
    start_agent(page)
    page.get_by_role("tab", name="Chat").click()
    page.locator("#talk").fill("What about")
    page.get_by_role("tab", name="What it does").click()
    page.get_by_role("tab", name="Chat").click()
    expect(page.locator("#talk")).to_have_value("What about")
    button(page, "Send to Scout").click()
    expect(page.locator("#talk")).to_have_value("")


def test_a_playbook_being_written_is_not_thrown_away(page):
    add_agent(page)
    button(page, "Add your own playbook").click()
    dialog = page.get_by_role("dialog")
    steps = dialog.locator("textarea[name=steps]")
    steps.fill("Look at the queue first.")
    # A text selection that ends beside the dialog is not a click beside it.
    box = steps.bounding_box()
    page.mouse.move(box["x"] + 30, box["y"] + 20)
    page.mouse.down()
    page.mouse.move(3, 3)
    page.mouse.up()
    expect(steps).to_have_value("Look at the queue first.")
    expect(button(page, "Keep writing")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(button(page, "Keep writing")).to_be_focused()
    button(page, "Keep writing").click()
    expect(steps).to_have_value("Look at the queue first.")
    page.mouse.click(3, 3)
    button(page, "Close without saving").click()
    expect(dialog).to_have_count(0)
    button(page, "Add your own playbook").click()
    page.keyboard.press("Escape")  # nothing written: no question
    expect(dialog).to_have_count(0)


# --- opening agents, touch and the keyboard ------------------------------------------------

def test_a_plain_click_opens_an_agent(page):
    """Screen readers and voice control send a click without any pointer or key."""
    start_agent(page)
    for opener in (".agent-card", ".mini-agent"):
        button(page, "Close Scout").click()
        expect(page.locator(".sheet")).to_have_count(0)
        page.locator(opener).evaluate("el => el.click()")
        expect(page.locator(".sheet")).to_have_count(1)
    button(page, "Close Scout").click()
    page.locator(".mini-agent").focus()
    page.keyboard.press("Space")
    expect(page.locator(".sheet")).to_have_count(1)


def test_dragging_an_agent_does_not_open_it(page):
    add_agent(page)
    button(page, "Close Scout").click()
    box = card(page).bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 40, y + 10, steps=4)
    expect(page.locator(".drag-ghost")).to_have_count(1)
    page.mouse.move(x, y, steps=4)
    page.mouse.up()
    expect(page.locator(".drag-ghost")).to_have_count(0)
    expect(page.locator(".sheet")).to_have_count(0)
    card(page).click()
    expect(page.locator(".sheet")).to_have_count(1)


def test_a_swipe_that_starts_on_an_agent_scrolls_the_page(page):
    if page.viewport_size["width"] > 500:
        pytest.skip("a touch screen")
    for name in ("Scout", "Ranger", "Pilot", "Mapper"):
        add_agent(page, name)
    button(page, "Close Mapper").click()
    # A finger comes after the panel is gone and the page has been drawn; a slow runner needs the wait.
    expect(page.locator(".sheet")).to_have_count(0)
    page.evaluate("""async () => {
        scrollTo(0, 0);
        window.seen = [];
        for (const type of ["pointerdown", "pointermove", "touchmove", "pointercancel", "touchend", "scroll"]) addEventListener(type, () => seen.push(type), true);
        for (let i = 0; i < 3; i++) await new Promise(requestAnimationFrame);
    }""")
    box = card(page).bounding_box()
    client = page.context.new_cdp_session(page)
    # Every movement by hand, so a failure can tell "no movement arrived" from "the page refused to scroll".
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    client.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for step in range(1, 11):
        client.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y - 20 * step}]})
    client.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    try:
        page.wait_for_function("scrollY > 100", timeout=3000)
    except PlaywrightError:
        why = page.evaluate("""([x, y]) => {
            const under = []; for (let el = document.elementFromPoint(x, y); el; el = el.parentElement)
                under.push([el.tagName, el.getAttribute("class"), getComputedStyle(el).touchAction, getComputedStyle(el).overflowY].join(" "));
            return { seen, under, scrollY, page: document.documentElement.scrollHeight, window: innerHeight, browser: navigator.userAgent };
        }""", [x, y])
        pytest.fail(f"the swipe did not scroll the page: {why}")
    expect(page.locator(".sheet")).to_have_count(0)
    expect(page.get_by_text("Tap an agent, then press Send … here", exact=False)).to_be_visible()
    expect(page.get_by_text("Drag", exact=False)).to_have_count(0)
    card(page).tap()
    expect(page.locator(".sheet")).to_have_count(1)


def test_the_webhook_address_and_its_copy_button_fit_in_the_dialog(page):
    page.route("**/api/github/webhook", lambda route: route.fulfill(json={
        "url": "https://abcdefghijklmnopqrstuvwxyz012345.lambda-url.eu-north-1.on.aws/hooks/github", "configured": False, "lastDelivery": None}))
    button(page, "Connect GitHub Actions").click()
    expect(button(page, "Copy the webhook URL")).to_be_in_viewport(ratio=1)
    assert page.locator(".drawer-body").evaluate("el => el.scrollWidth <= el.clientWidth")


def test_the_keyboard_keeps_its_place(page):
    add_agent(page)
    expect(card(page)).to_be_focused()
    add_project(page)
    button(page, "Send Scout here").focus()
    page.keyboard.press("Enter")
    expect(button(page, "Start agent")).to_be_focused()
    page.keyboard.press("Enter")
    expect(button(page, "Starting…")).to_be_focused()
    expect(button(page, "Save changes")).to_be_focused()
    button(page, "Close Scout").focus()
    page.keyboard.press("Enter")
    expect(card(page)).to_be_focused()


def test_the_help_after_the_last_button_can_be_reached(page):
    page.route("**/api/github/repos", lambda route: route.fulfill(json={"repos": [], "privateVisible": False}))
    button(page, "Add a project").first.click()
    page.evaluate("""() => { const real = window.fetch;  // GitHub can't show the project, so its number is asked for
      window.fetch = (url, init) => (url === "/api/repos" ? Promise.resolve(new Response(JSON.stringify(
        { error: "hidden wasn't found on GitHub. If it's private, add it with its number." }), { status: 400 })) : real(url, init)); }""")
    page.get_by_role("textbox", name="Project name").fill("hidden")
    page.keyboard.press("Enter")
    expect(page.get_by_role("textbox", name="Project number")).to_be_focused()
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.textContent") == "How do I find it?"
    page.keyboard.press("Tab")
    expect(button(page, "Done")).to_be_focused()  # still inside the dialog


# --- what a refresh must leave alone -------------------------------------------------------

def test_a_refresh_leaves_scroll_and_details_alone(page):
    poll_quickly(page)
    start_agent(page)
    details = page.locator(".sheet details", has_text="Technical details")
    details.locator("summary").click()
    button(page, "Add a project").first.click()
    body = page.locator(".drawer-body")
    expect(page.locator(".repo-row").first).to_be_visible()
    page.set_viewport_size({"width": page.viewport_size["width"], "height": 420})
    body.evaluate("el => { el.scrollTop = 60; el.sameNode = true; }")
    wait_for_polls(page)
    assert body.evaluate("el => el.sameNode") is True  # nothing new, so nothing is drawn again
    api(page, "POST", "/api/agents", {"name": "Ranger"})
    expect(card(page, "Ranger")).to_be_attached()
    assert body.evaluate("el => el.sameNode") is None  # drawn again, and still at the same place
    assert body.evaluate("el => el.scrollTop") == 60
    assert details.evaluate("el => el.open")


def test_the_chat_shows_what_someone_else_asks(page):
    poll_quickly(page)
    start_agent(page)
    page.get_by_role("tab", name="Chat").click()
    api(page, "POST", f"/api/agents/{agent_id(page)}/messages", {"text": "Is the queue stuck?"})
    expect(page.get_by_text("Is the queue stuck?")).to_be_visible()
    expect(page.get_by_text("Want me to open an issue", exact=False)).to_be_visible(timeout=20000)


def test_a_second_picture_to_scan_says_that_the_first_is_over(page):
    page.wait_for_function("window.crewDev")
    page.evaluate("Object.assign(crewDev.signin, { step: 'mfasetup', secret: 'JBSWY3DPEHPK3PXP', email: 'operator@example.com' }); crewDev.renderStart()")
    expect(page.get_by_text("Scanned a picture here before? Delete that Crew Room entry in your app first. Only the newest picture works.")).to_be_visible()
    assert fits(page)


def test_a_cut_off_answer_stays_with_a_note(page):
    start_agent(page)
    now = 1766480000000
    lines = [{"key": f"{now}-0", "role": "operator", "text": "Is the queue stuck?", "done": True, "at": now},
             {"key": f"{now}-1", "role": "agent", "text": "It has 40 messages.", "done": True, "at": now, "note": "This reply was cut off. Please ask again."}]
    page.route("**/api/agents/*/messages", lambda route: route.fulfill(json={"messages": lines, "busy": False, "older": True}))
    page.get_by_role("tab", name="Chat").click()
    expect(page.get_by_text("It has 40 messages.")).to_be_visible()
    expect(page.get_by_text("This reply was cut off. Please ask again.")).to_be_visible()
    expect(page.get_by_text("Older messages are not shown.")).to_be_visible()
    assert fits(page)


def test_a_broken_change_says_that_the_agent_still_watches(page):
    start_agent(page)

    def broken(route):
        board = route.fetch().json()
        board["agents"][0].update(status="error", error="Scout could not be deployed: AccessDeniedException: no", staleOrders=True)
        route.fulfill(json=board)
    page.route("**/api/board", broken)
    page.reload()
    button(page, "Scout, ", exact=False).first.click()
    expect(page.get_by_text(f"Scout still looks into the alarms of {PROJECT}. Only your last change is missing.")).to_be_visible()
    expect(page.get_by_text("the new standing instructions", exact=False)).to_be_visible()


def test_after_github_was_registered_again_save_changes_can_be_pressed(page):
    start_agent(page)

    def again(route):
        board = route.fetch().json()
        board["agents"][0]["staleRepos"] = [PROJECT]
        route.fulfill(json=board)
    page.route("**/api/board", again)
    page.reload()
    button(page, "Scout, ", exact=False).first.click()
    expect(page.locator("#sheet-foot")).to_contain_text(f"will connect again to {PROJECT}")
    expect(button(page, "Save changes")).not_to_have_attribute("aria-disabled", "true")
    assert fits(page)


def chat_answers(page, lines):
    """What the chat says from now on; None: it cannot be read."""
    def answer(route):
        if route.request.method != "GET":
            route.fallback()
        elif lines is None:
            route.fulfill(status=500, json={"error": "something broke; see the logs"})
        else:
            route.fulfill(json={"busy": False, "messages": lines})
    page.unroute("**/api/agents/*/messages")
    page.route("**/api/agents/*/messages", answer)


def test_a_shared_chat_says_who_wrote_what_and_when(page):
    start_agent(page)
    now = page.evaluate("Date.now()")
    old = now - 3 * 86400 * 1000
    chat_answers(page, [{"key": str(i), "role": "operator", "by": by, "text": text, "at": at, "done": True} for i, (by, text, at) in enumerate([
        ("colleague@example.com", "Is the queue stuck?", old), ("colleague@example.com", "It looks slow.", old), ("operator@example.com", "I look at it now.", now)])])
    page.get_by_role("tab", name="Chat").click()
    lines = page.locator(".line.operator")
    expect(lines).to_have_count(3)
    expect(page.locator(".line.operator .who-tag")).to_have_text(["colleague@example.com"])  # once, above the first line
    expect(lines.nth(1).locator(".sr")).to_have_text("colleague@example.com: ")
    expect(lines.nth(2).locator(".sr")).to_have_text("You: ")
    year = page.evaluate("at => String(new Date(at).getFullYear())", old)
    expect(lines.nth(1).locator(".stamp")).to_contain_text(year)  # not from today
    expect(lines.nth(2).locator(".stamp")).not_to_contain_text(page.evaluate("at => String(new Date(at).getFullYear())", now))
    assert page.evaluate("at => String(new Date(at).getFullYear())", now) in lines.nth(2).locator(".stamp").get_attribute("title")
    assert fits(page)


def test_a_new_conversation_is_asked_first(page):
    start_agent(page)
    page.get_by_role("tab", name="Chat").click()
    page.locator("#talk").fill("What needs attention?")
    button(page, "Send to Scout").click()
    expect(button(page, "Send to Scout")).to_be_visible(timeout=15000)
    button(page, "New conversation").click()
    expect(page.get_by_text("Start a new conversation? This clears the chat with Scout for everybody.")).to_be_visible()
    expect(button(page, "Keep this chat")).to_be_focused()
    assert fits(page)
    page.keyboard.press("Enter")
    expect(button(page, "New conversation")).to_be_focused()
    expect(page.get_by_text("What needs attention?")).to_be_visible()
    button(page, "New conversation").click()
    button(page, "New conversation").click()
    expect(page.get_by_text("Scout is ready to chat.", exact=False)).to_be_visible()
    assert api(page, "GET", f"/api/agents/{agent_id(page)}/messages")["messages"] == []


def test_a_chat_that_cannot_be_read_does_not_look_empty(page):
    page.expected += ["500"]
    start_agent(page)
    chat_answers(page, None)
    page.get_by_role("tab", name="Chat").click()
    expect(page.get_by_text("We couldn't load this chat.")).to_be_visible()
    expect(page.locator(".chip-ask")).to_have_count(0)
    waiting = []
    page.unroute("**/api/agents/*/messages")
    page.route("**/api/agents/*/messages", waiting.append)
    page.locator('[data-keep="load-chat"]').click()
    expect(page.get_by_text("Loading the chat…")).to_be_visible()
    expect(page.locator(".chip-ask")).to_have_count(0)
    for route in waiting:
        route.fulfill(json={"busy": False, "messages": []})
    expect(page.get_by_text("Scout is ready to chat.", exact=False)).to_be_visible()
    expect(page.locator(".chip-ask")).to_have_count(3)
    expect(page.locator("#talk")).to_be_focused()


def test_the_message_box_says_when_it_is_nearly_full(page):
    start_agent(page)
    page.get_by_role("tab", name="Chat").click()
    page.locator("#talk").fill("x" * 7990)
    expect(page.locator("#talk-status")).to_have_text("10 characters left")
    page.locator("#talk").fill("x" * 8000)
    expect(page.locator("#talk-status")).to_have_text("This is the most for one message.")
    page.locator("#talk").fill("short")
    expect(page.locator("#talk-status")).to_have_text("Enter to send, Shift+Enter for a new line")


def test_the_buttons_that_are_named_exist(page):
    add_agent(page)
    add_project(page)
    button(page, "Scout, ", exact=False).first.click()
    button(page, "Send Scout here").click()
    expect(page.locator(".toast").last).to_contain_text("Check what it can do, then press Start agent.")
    expect(button(page, "Start agent")).to_be_visible()
    expect(page.locator(".map-head")).to_contain_text("then press Start agent.")


def test_a_project_with_an_agent_says_how_to_remove_it(page):
    start_agent(page)
    remove = button(page, f"Remove {PROJECT}")
    remove.click(force=True)
    expect(page.locator(".toast").last).to_contain_text(f"Open Scout, take it off {PROJECT} and press Save changes.")
    button(page, f"Take Scout off {PROJECT}").click()
    remove.click(force=True)
    expect(page.locator(".toast").last).to_contain_text(f"Scout is still moving away from {PROJECT}.")
    assert "still moving away" in remove.get_attribute("title")


def test_reading_back_while_an_answer_grows(page):
    start_agent(page)
    page.get_by_role("tab", name="Chat").click()
    log = page.locator("#dialog")
    for turn in (1, 2):  # the second answer grows below a full screen
        page.locator("#talk").fill("What needs attention?")
        button(page, "Send to Scout").click()
        expect(page.locator(".typing")).to_have_count(1)
        if turn == 1:
            expect(button(page, "Send to Scout")).to_be_visible(timeout=15000)
    assert log.evaluate("el => el.scrollHeight - el.scrollTop - el.clientHeight") < 48  # follows its newest line
    log.evaluate("el => { el.scrollTop = 0; }")
    before = page.locator(".typing").inner_text()
    page.wait_for_function("before => document.querySelector('.typing')?.innerText !== before", arg=before)
    assert log.evaluate("el => el.scrollTop") == 0


MARKDOWN = """## Root cause
The **worker** stopped, see [PR 12](https://github.com/acme-ab/shop/pull/12).

1. Check `queue.py`
2. Look at https://example.com/runs/7.

- one
- [two](javascript:alert(1))

```
# not a heading
- https://example.com/code
```"""


def test_chat_draws_headings_lists_and_safe_links(page):
    html = page.evaluate("""async (text) => { const { renderMarkdownLite } = await import("/markdown.js");
      const box = document.createElement("div"); box.append(...renderMarkdownLite(text)); return box.innerHTML; }""", MARKDOWN)
    link = '<a href="{0}" target="_blank" rel="noopener noreferrer">{1}</a>'.format
    assert html == (
        "<p dir=\"auto\"><strong>Root cause</strong></p>"
        f"<p dir=\"auto\">The <strong>worker</strong> stopped, see {link('https://github.com/acme-ab/shop/pull/12', 'PR 12')}.</p>"
        f"<ol><li dir=\"auto\">Check <code>queue.py</code></li><li dir=\"auto\">Look at {link('https://example.com/runs/7', 'https://example.com/runs/7')}.</li></ol>"
        "<ul><li dir=\"auto\">one</li><li dir=\"auto\">[two](javascript:alert(1))</li></ul>"
        "<pre># not a heading\n- https://example.com/code</pre>")


def test_an_agent_that_was_never_started_says_so(page):
    add_agent(page)
    expect(card(page)).to_contain_text("Not started yet")


# --- small things that were wrong ------------------------------------------------------------

LONG = "a" * 90


def focused(page) -> str:
    return page.evaluate("document.activeElement === document.body ? '' : document.activeElement.textContent || document.activeElement.id")


def test_going_back_to_the_agents_shows_the_top_of_the_page(page):
    page.evaluate("location.hash = 'cases'")
    expect(page.get_by_role("link", name="Cases")).to_have_attribute("aria-current", "page")
    page.evaluate("location.hash = 'agents'")
    expect(page.get_by_role("heading", name="Your agents")).to_be_attached()
    assert page.evaluate("[scrollY, document.activeElement.id]") == [0, "content"]


@pytest.mark.parametrize("leave", ["sign out", "close"])
def test_a_removal_is_not_lost_by_leaving_while_undo_is_shown(page, leave):
    add_project(page)
    button(page, f"Remove {PROJECT}").click()
    expect(button(page, "Undo")).to_be_visible()
    if leave == "sign out":
        button(page, "Sign out").click()
        expect(button(page, "Undo")).to_have_count(0)
    else:
        page.reload()
    page.wait_for_timeout(300)
    assert PROJECT not in [r["name"] for r in page.request.get(page.url.split("#")[0] + "api/board").json()["repos"]]


def test_the_name_of_the_last_agent_is_not_filled_in_again(page):
    page.route("**/api/agents", lambda route: route.abort())
    page.expected.append("Failed to load resource")
    button(page, "Add an agent").first.click()
    page.keyboard.type("Scout")
    page.keyboard.press("Enter")
    field = page.locator("#recruit-name")
    expect(field).to_have_value("Scout")  # it did not work, so the name is kept
    page.unroute("**/api/agents")
    field.press("Enter")
    expect(card(page)).to_be_visible()
    expect(field).to_have_count(0)
    button(page, "Add an agent").first.click()
    expect(field).to_have_value("")


def test_the_keyboard_keeps_its_place_after_cancel_and_remove(page):
    button(page, "Add an agent").first.click()
    button(page, "Cancel").click()
    assert "Add an agent" in focused(page)
    add_project(page)
    button(page, f"Remove {PROJECT}").click()
    assert "Add a project" in focused(page)


def test_the_agents_screen_says_when_it_is_out_of_date(page):
    poll_quickly(page)
    add_agent(page)
    page.expected.append("Failed to load resource")
    page.route("**/api/board", lambda route: route.fulfill(status=500, json={"error": "Something broke on our side."}))
    note = page.get_by_text("This may be out of date.", exact=False)
    expect(note).to_be_visible()
    expect(card(page)).to_be_visible()
    assert fits(page)
    page.unroute("**/api/board")
    expect(note).to_have_count(0)


def test_long_names_and_texts_fit_in_the_dialogs(page):
    add_agent(page, "W" * 24)
    page.locator(".agent-card").first.click()
    page.locator(".sheet .btn.danger").click()
    dialog = page.locator(".confirm-dialog")
    expect(dialog).to_be_visible()
    assert dialog.evaluate("el => [el, ...el.querySelectorAll('h2, p')].every((x) => x.scrollWidth <= x.clientWidth + 1)")
    page.keyboard.press("Escape")
    add_project(page)

    def renamed(route):
        board = route.fetch().json()
        board["repos"][0]["name"] = LONG
        route.fulfill(json=board)
    page.route("**/api/board", renamed)
    page.reload()
    page.get_by_role("button", name=f"Change what the agent may do on {LONG}").click()
    head = page.locator(".policy-dialog > header")
    close = head.get_by_role("button", name="Close")
    expect(close).to_be_in_viewport(ratio=1)
    assert head.evaluate("el => el.scrollWidth <= el.clientWidth") and fits(page)


def test_a_failing_refresh_leaves_what_is_typed_alone(page):
    poll_quickly(page)
    page.expected.append("Failed to load resource")
    page.route("**/api/agents", lambda route: route.abort())
    button(page, "Add an agent").first.click()
    page.keyboard.type("Scout")
    page.keyboard.press("Enter")
    field = page.locator("#recruit-name")
    expect(field).to_have_value("Scout")
    field.fill("Ranger")
    field.evaluate("el => { el.dataset.same = 'yes'; }")
    page.route("**/api/board", lambda route: route.fulfill(status=500, json={"error": "Broke."}))
    expect(page.locator(".stale")).to_be_visible()
    assert page.locator("[data-same]").input_value() == "Ranger"  # nothing was drawn again
    page.unroute("**/api/board")
    expect(page.locator(".stale")).to_be_hidden()
    page.evaluate("async () => (await import('/ui.js')).shell.render()")
    expect(field).to_have_value("Ranger")


def test_removing_a_project_does_not_move_the_page(page):
    for name in ("orders-service", "web-storefront", "platform-infra"):
        page.request.post(page.url.split("#")[0] + "api/repos", data={"name": name})
    page.reload()
    last = page.locator(".island").last
    last.get_by_role("button", name="Remove", exact=False).scroll_into_view_if_needed()
    page.evaluate("document.documentElement.style.minHeight = '5000px'")  # the page keeps its height
    page.wait_for_timeout(100)
    before = page.evaluate("scrollY")
    last.get_by_role("button", name="Remove", exact=False).click()
    expect(page.locator(".island")).to_have_count(2)
    assert before > 0 and abs(page.evaluate("scrollY") - before) < 5


def test_a_project_added_again_by_name_after_remove_stays(page):
    page.clock.install()
    add_project(page)
    button(page, f"Remove {PROJECT}").click()
    button(page, "Add a project").first.click()
    form = page.locator(".import-foot")
    form.get_by_role("textbox").first.fill(PROJECT)
    form.get_by_role("textbox").first.press("Enter")
    expect(page.get_by_role("article", name=f"Project {PROJECT}")).to_be_attached()
    expect(button(page, "Undo")).to_have_count(0)
    page.clock.run_for(9000)
    assert [r["name"] for r in api(page, "GET", "/api/board")["repos"]] == [PROJECT]


def test_a_slack_channel_the_agent_could_not_move_to_can_be_tried_again(page):
    start_agent(page)
    expect(page.locator("#sheet-foot")).to_contain_text("Nothing to do")
    sent, answers = [], ["failed", "linked"]

    channel = {"id": "slack-C0123ABCD9", "kind": "slack", "name": "#orders", "confirmedAt": 1766480000}

    def board(route):
        body = route.fetch().json()
        body["slack"] = {**(body.get("slack") or {}), "connected": True}
        body["repos"][0].update(channels=[channel], mentions={})
        body["agents"][0].update(slackLinks=[{"channel": "C0123ABCD9", "status": "invalid"}])
        route.fulfill(json=body)

    def owner(route):
        sent.append(route.request.post_data_json)
        route.fulfill(json={"channels": [channel], "mentions": {}, "agentSlack": answers.pop(0)})
    rows = [{**channel, "lastOkAt": 0, "problem": "", "usedBy": [PROJECT], "default": False, "mentions": {}, "agentPosts": "invalid"}]
    page.route("**/api/board", board)
    page.route("**/api/channels", lambda route: route.fulfill(json={"channels": rows, "defaults": [], "slackTeamId": "", "email": {"set": False, "confirmedAt": 0, "problem": "", "always": True}}))
    page.route("**/api/repos/*/owner", owner)
    page.reload()
    button(page, "Scout, ", exact=False).first.click()
    expect(page.locator("#sheet-foot")).to_contain_text("isn't linked yet")
    assert button(page, "Save changes").get_attribute("aria-disabled") is None
    button(page, f"Change who hears about {PROJECT}").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Save", exact=True).click()
    expect(page.locator(".toast").last).to_contain_text("Press Save again to try once more.")
    dialog.get_by_role("button", name="Save", exact=True).click()  # the dialog stays open for that
    expect(dialog).to_have_count(0)
    expect(page.locator(".toast").last).to_have_text(f"Saved. Updates about {PROJECT} go to this channel.")
    assert sent == [{"channels": ["slack-C0123ABCD9"], "mentions": {}}] * 2


# --- answers that come late ----------------------------------------------------------------


def hold(page, method, path, status=None):
    """Holds the next such request, with the answer it has now. Returns the list of held answers."""
    held = []

    def keep(route):
        if route.request.method != method or held:
            route.fallback()
            return
        answer = {"status": status, "json": {}} if status else {"response": route.fetch()}
        held.append(lambda: route.fulfill(**answer))
    page.route(path, keep)
    return held


def wait_for(page, held):
    for _ in range(500):
        if held:
            return
        page.wait_for_timeout(20)
    raise AssertionError("the request never came")


def release(page, held):
    held[0]()
    page.wait_for_timeout(300)  # what it would undo is undone by then


# The board refreshes when the test says so, so that no newer one hides what an older one did.
POLL_BY_HAND = "const every = window.setInterval; window.setInterval = (run, ms, ...rest) => { if (ms === 20000) window.poll = run; return every(run, ms, ...rest); };"


def older_board(page):
    """A refresh that has read the board already, and answers only when it is released."""
    held = hold(page, "GET", "**/api/board")
    page.evaluate("poll()")
    wait_for(page, held)
    return held


@pytest.fixture
def by_hand(page):
    page.add_init_script(POLL_BY_HAND)
    page.reload()
    page.wait_for_function("Boolean(window.poll)")
    return page


def test_a_new_playbook_stays_picked_when_an_older_board_arrives(by_hand):
    page = by_hand
    add_agent(page)
    button(page, "Add your own playbook").click()
    dialog = page.get_by_role("dialog")
    dialog.locator("[name=title]").fill("Look for late parcels")
    dialog.locator("[name=when]").fill("When orders wait too long.")
    dialog.locator("[name=steps]").fill("Look at the queue first.")
    boards, late = [], True  # this one, and the refresh after the save: both wait
    page.route("**/api/board", lambda route: boards.append((route, route.fetch())) if late else route.fallback())
    page.evaluate("poll()")
    wait_for(page, boards)
    button(page, "Save playbook").click()
    expect(page.get_by_text("is saved and picked for Scout", exact=False)).to_be_visible()
    route, answer = boards[0]
    route.fulfill(response=answer)
    page.wait_for_timeout(300)
    late = False
    for route, answer in boards[1:]:
        route.fulfill(response=answer)
    row = page.get_by_role("checkbox", name="Look for late parcels")
    expect(row).to_be_checked()
    page.wait_for_timeout(300)
    expect(row).to_be_checked()


def test_a_new_agent_and_a_removed_one_stay_so_when_an_older_board_arrives(by_hand):
    page = by_hand
    held = older_board(page)
    add_agent(page)
    expect(instructions(page)).to_be_visible()
    instructions(page).fill("Mine")
    release(page, held)
    expect(card(page)).to_be_visible()
    expect(instructions(page)).to_have_value("Mine")

    held = older_board(page)
    page.locator("#sheet-foot").get_by_role("button", name="Remove", exact=True).click()
    page.get_by_role("alertdialog").get_by_role("button", name="Remove Scout").click()
    expect(card(page)).to_have_count(0)
    release(page, held)
    expect(card(page)).to_have_count(0)


def test_an_added_project_stays_when_an_older_board_arrives(by_hand):
    page = by_hand
    held = older_board(page)
    add_project(page)
    release(page, held)
    expect(page.get_by_role("article", name=f"Project {PROJECT}")).to_be_attached()


@pytest.mark.parametrize("status", [200, 504])
def test_a_start_that_ends_after_signing_out_leaves_the_sign_in_form_alone(page, status):
    page.expected += ["504", "401"]
    add_agent(page)
    held = hold(page, "PUT", "**/api/agents/*", status)
    button(page, "Start agent").click()
    wait_for(page, held)
    page.evaluate("document.getElementById('toasts').replaceChildren()")
    if page.viewport_size["width"] < 500:
        page.keyboard.press("Escape")
    button(page, "Sign out").click()
    button(page, "Get started").click()
    page.get_by_label("Email").fill("ann@example.com")
    page.get_by_label("Password", exact=True).fill("made-up-for-this-test")
    asked = []
    page.on("request", lambda request: asked.append(request.url))
    release(page, held)
    assert page.locator("#toasts > *").count() == 0  # at once: a message goes away by itself
    expect(page.get_by_label("Email")).to_have_value("ann@example.com")
    expect(page.get_by_label("Password", exact=True)).to_have_value("made-up-for-this-test")
    assert asked == []


def in_again(page):
    """Signs in on the form without Cognito, which this crew room does not have."""
    page.route("https://cognito-idp.*/**", lambda route: route.fulfill(json={"AuthenticationResult": {"AccessToken": "again", "RefreshToken": "r2"}}))
    if button(page, "Get started").is_visible():
        button(page, "Get started").click()
    page.get_by_label("Email").fill("ann@example.com")
    page.get_by_label("Password", exact=True).fill("made-up-for-this-test")
    button(page, "Sign in").click()
    expect(page.get_by_role("navigation", name="Screens")).to_be_visible(timeout=10000)


@pytest.mark.parametrize("when", ["shown", "on its way"])
def test_a_webhook_secret_is_gone_when_the_session_ends(by_hand, when):
    page = by_hand
    page.expected.append("401")
    secret = "made-up-secret-of-the-first-person"
    held = []

    def made(route):
        answer = lambda: route.fulfill(json={"url": "https://example.com/hook", "secret": secret})  # noqa: E731
        held.append(answer) if when == "on its way" else answer()
    page.route("**/api/github/webhook", lambda route: made(route) if route.request.method == "POST" else route.fallback())
    button(page, "Connect GitHub Actions").first.click()
    button(page, "Create secret").click()
    if when == "shown":
        expect(page.get_by_text(secret)).to_be_visible()
    else:
        wait_for(page, held)
    page.route("**/api/board", lambda route: route.fulfill(status=401, json={"error": "expired"}))
    page.evaluate("poll()")
    expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()
    page.unroute("**/api/board")
    in_again(page)
    if held:
        release(page, held)
    expect(page.locator(".actions-dialog")).to_have_count(0)
    assert secret not in page.content()
    button(page, "Connect GitHub Actions").first.click()
    expect(page.locator(".actions-dialog .make-secret")).to_be_visible()
    assert secret not in page.content()


def test_a_playbook_saved_after_the_session_ended_does_not_reach_the_next_person(by_hand):
    page = by_hand
    page.expected.append("401")
    add_agent(page)
    button(page, "Add your own playbook").click()
    dialog = page.get_by_role("dialog")
    dialog.locator("[name=title]").fill("Look for late parcels")
    dialog.locator("[name=when]").fill("When orders wait too long.")
    dialog.locator("[name=steps]").fill("Look at the queue first.")
    held = hold(page, "POST", "**/api/skills")
    button(page, "Save playbook").click()
    wait_for(page, held)
    page.route("**/api/board", lambda route: route.fulfill(status=401, json={"error": "expired"}))
    page.evaluate("poll()")
    expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()
    page.unroute("**/api/board")
    in_again(page)
    page.evaluate("document.getElementById('toasts').replaceChildren()")
    release(page, held)
    assert page.locator("#toasts > *").count() == 0  # at once: a message goes away by itself
