"""Other tools in Setup and on an agent's sheet, on the real backend with pretend tool servers
(tests/fake_tools.py)."""

from playwright.sync_api import expect
from test_crew_room import add_agent, add_project, button, fits
from test_real_backend import get, visit

URL = "https://docs.example.com/mcp"
KEY = "read-key-51515151"


def field(page, name):
    return page.locator(f"[name={name}]")


def to_key(page, url=URL, name="Team docs"):
    field(page, "tools-url").fill(url)
    field(page, "tools-name").fill(name)
    button(page, "Next").click()
    expect(field(page, "tools-key")).to_be_focused()


def connect(page):
    visit(page, "setup/tools")
    to_key(page)
    field(page, "tools-key").fill(KEY)
    page.keyboard.press("Enter")
    expect(page.get_by_text("This server says these tools only read.")).to_be_visible()
    button(page, "Connect").click()
    expect(page.locator(".tool-row").get_by_text("Team docs", exact=True)).to_be_visible()


def tall_enough(page):
    """Every button and tile of the step can be hit with a thumb."""
    return page.evaluate("""[...document.querySelectorAll('.tools-step button, .tools-step .btn, .tools-step .choice, .tools-step .cartridge, .tools-step .input')]
        .filter((e) => e.getBoundingClientRect().height < 43.5).map((e) => e.textContent || e.name)""") == []


def test_connecting_a_server_one_small_step_at_a_time(page):
    page.expected.append("400")
    visit(page, "setup")
    button(page, "Show the optional steps").click()
    step = page.locator('[data-place="setup.tools"]')
    step.get_by_role("button").first.click()
    expect(step).to_contain_text("Let agents read more places")
    button(page, "Connect a tool").click()
    expect(page.get_by_role("heading", level=2, name="Other tools")).to_be_visible()
    expect(page.get_by_text("Servers that open a sign-in window are not supported yet.")).to_be_visible()  # before anything is typed
    expect(page.get_by_text("1 of 3")).to_be_visible()
    button(page, "Next").click()
    expect(page.get_by_role("alert")).to_contain_text("Type the whole address")
    to_key(page)
    expect(page.get_by_text("Use a key that can only read.")).to_be_visible()
    expect(page.get_by_text("AWS keeps it.")).to_be_visible()
    assert page.locator(".tools-step .btn.go").count() == 1 and tall_enough(page) and fits(page)
    field(page, "tools-key").fill("wrong-key")
    button(page, "Look at its tools").click()
    expect(page.get_by_role("alert")).to_contain_text("did not accept this key")
    expect(field(page, "tools-key")).to_have_value("wrong-key")  # what was typed stays
    field(page, "tools-key").fill(KEY)
    button(page, "Look at its tools").click()
    tiles = page.locator(".tools-step .cartridge input")
    expect(tiles).to_have_count(3)
    expect(page.locator(".tools-step .cartridge", has_text="Search the pages")).to_contain_text("search_pages")  # its name too, not only what the server calls it
    assert all(tiles.nth(i).is_checked() for i in range(3))
    expect(page.get_by_text("4 tools were left out because they can change things or do not say.")).to_be_visible()
    expect(page.get_by_text("While an agent uses other tools, its fixes always wait for a person.")).to_be_visible()
    assert page.locator(".tools-step .btn.go").count() == 1 and tall_enough(page) and fits(page)
    page.get_by_text("List the spaces").click()
    button(page, "Connect").click()
    row = page.locator(".tool-row")
    expect(row).to_contain_text("2 tools, no agent uses it yet")
    assert fits(page) and tall_enough(page)
    assert KEY not in page.content() and KEY not in page.url
    assert KEY not in page.evaluate("JSON.stringify([{...localStorage}, {...sessionStorage}])")
    visit(page, "setup")
    expect(page.locator('[data-place="setup.tools"]')).to_contain_text("Agents can read Team docs")


def test_a_server_with_nothing_to_read_and_one_with_a_sign_in_window(page):
    page.expected.append("400")
    visit(page, "setup/tools")
    to_key(page, "https://writes.example.com/mcp")
    field(page, "tools-key").fill(KEY)
    button(page, "Look at its tools").click()
    expect(page.get_by_text("None of its tools can be used here.")).to_be_visible()
    expect(button(page, "Connect")).to_have_count(0)
    button(page, "Back").click()
    button(page, "Back").click()
    expect(field(page, "tools-name")).to_have_value("Team docs")
    to_key(page, "https://signin.example.com/mcp")
    button(page, "Look at its tools").click()
    expect(page.get_by_role("alert")).to_contain_text("sign-in window")


def test_an_agent_uses_it(page):
    connect(page)
    visit(page, "agents")
    add_agent(page)
    add_project(page)
    button(page, "Scout, ", exact=False).first.click()
    button(page, "Send Scout here").click()
    sheet = page.locator(".sheet")
    expect(sheet.get_by_text("3 tools from docs.example.com")).to_be_visible()
    sheet.locator(".sees .cartridge", has_text="Team docs").click()
    expect(sheet.locator("#sheet-foot")).to_contain_text("will read Team docs")
    assert fits(page)
    button(page, "Start agent").click()
    expect(page.get_by_text("Scout is ready to help", exact=False)).to_be_visible(timeout=15000)
    board = get(page, "api/board")
    assert board["agents"][0]["tools"][0]["state"] == "ok" and not board["repos"][0]["waitsForPerson"]  # no fix goes live by itself here
    visit(page, "setup/tools")
    expect(page.locator(".tool-row")).to_contain_text("used by Scout")


def test_removing_asks_first_and_can_be_kept(page):
    connect(page)
    page.locator(".tool-row").get_by_role("button", name="Remove Team docs").click()
    expect(page.get_by_text("You need its key to connect it again.")).to_be_visible()
    expect(button(page, "Keep it")).to_be_focused()
    button(page, "Keep it").click()
    expect(button(page, "Remove Team docs")).to_be_focused()
    button(page, "Remove Team docs").click()
    assert fits(page)
    button(page, "Remove").click()
    expect(page.locator(".tool-row")).to_have_count(0)
    expect(page.get_by_text("1 of 3")).to_be_visible()  # ready for the next one
    assert get(page, "api/tools")["tools"] == []


def test_changing_the_tools_needs_the_key_again(page):
    connect(page)
    button(page, "Change the tools of Team docs").click()
    expect(page.get_by_text("1 of 2")).to_be_visible()
    expect(field(page, "tools-key")).to_have_value("")
    expect(page.get_by_text("This key is not stored. Agents go on with the key that AWS already has.")).to_contain_text("remove the server and connect it again")
    expect(page.get_by_text("AWS keeps it")).to_have_count(0)
    assert fits(page)
    field(page, "tools-key").fill(KEY)
    button(page, "Look at its tools").click()
    page.get_by_text("Read a page").click()
    button(page, "Save").click()
    expect(page.locator(".tool-row")).to_contain_text("2 tools")


def test_what_is_opened_right_after_connecting_stays_open(page):
    visit(page, "setup/tools")
    to_key(page)
    page.evaluate("""() => { const real = window.fetch;  // the board takes its time after the save
        window.fetch = async (url, ...more) => { const reply = await real(url, ...more);
            if (String(url).includes("/api/board")) { await new Promise((done) => setTimeout(done, 1500)); window.boardCame = true; }
            return reply; }; }""")
    field(page, "tools-key").fill(KEY)
    page.keyboard.press("Enter")
    button(page, "Connect").click()
    page.evaluate("window.boardCame = false")
    button(page, "Change the tools of Team docs").click()
    page.wait_for_function("window.boardCame")
    page.wait_for_timeout(300)
    expect(field(page, "tools-key")).to_be_visible()


def test_finishing_a_server_from_the_console_says_which_key_agents_use(page):
    server = {"id": "svc-console", "name": "wiki", "host": "docs.example.com", "tools": [], "leftOut": 0, "agents": [],
              "state": "unfinished", "problem": "", "gone": False, "here": False}
    page.route("**/api/tools", lambda route: route.fulfill(json={"tools": [server], "problem": ""}))
    visit(page, "setup/tools")
    button(page, "Finish wiki").click()
    expect(page.get_by_text("This key is not stored.")).to_contain_text("its key can only be changed there. That key must only be able to read.")
    expect(page.get_by_text("AWS keeps it")).to_have_count(0)
    expect(page.get_by_text("remove the server and connect it again")).to_have_count(0)
    assert fits(page)


def test_an_agent_that_was_busy_is_named_after_a_change(page):
    connect(page)
    shown = get(page, "api/tools")["tools"][0]
    page.route(f"**/api/tools/{shown['id']}", lambda route: route.fulfill(json={"tool": shown, "later": ["Pixel"]}))
    button(page, "Change the tools of Team docs").click()
    field(page, "tools-key").fill(KEY)
    button(page, "Look at its tools").click()
    button(page, "Save").click()
    expect(page.get_by_text("Pixel was busy and still has the old list. Press Change and save it again in a moment.")).to_be_visible()
