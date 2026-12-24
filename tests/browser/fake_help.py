"""Help's side of the HTTP API, in memory, in the shapes of tests/fixtures/assistant_contract.json.

Every body the page sends is held against the contract's example request, so a wrong field fails here.
`script` is what the next answers do: a list of steps (each is one read of the page), or a refusal.
"""

import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

CONTRACT = json.loads((Path(__file__).resolve().parent.parent / "fixtures" / "assistant_contract.json").read_text())
ROUTES = {(r["method"], r["path"]): r for r in CONTRACT["routes"]}
PLACES, LIMITS = CONTRACT["places"], CONTRACT["limits"]

SIGN_IN_HELP = """## Sign-in problems

| What you see | What to do |
| --- | --- |
| *Wrong e-mail or password* | Check the address. After five tries, wait
| *The code did not match* | Set the clock of your phone to automatic, then try the next code |
"""

GUIDE = {
    "parts": [{"id": "when-something-is-wrong", "title": "When something is wrong"}, {"id": "servicenow-tickets-preview", "title": "12.1 ServiceNow tickets (Preview)"}],
    "errors": [
        {"see": "*The agent is paused*", "means": "Somebody paused it. **History** shows who", "do": "Press **Resume** when it is safe"},
        {"see": "*Something went wrong on our side …*", "means": "The crew room's own server had a fault", "do": "Try again in a minute. If it stays, send your admin the time"},
    ],
}
PART = """This part is *optional*. It takes about
ten minutes. See [Part 6](#part-6) first.

1. Open **Setup**, then **ServiceNow**.
2. Type the address.

> A person closes tickets.

| Setting | What it does | Default |
| --- | --- | --- |
| `SERVICENOW_MODE` | Whether work notes are written | `off` |
"""


def line(key, role, text="", **more):
    known = ROUTES["GET", "/api/assistant"]["responses"][0]["body"]["messages"][1]
    assert set(more) <= set(known), set(more) - set(known)
    return {"key": key, "role": role, "text": text, "at": int(key.split("-")[0]), "done": True, "status": "", "looking": "",
            "files": [], "about": "", "spoken": False, "places": [], "sources": [], "cut": False, "code": "", **more}


def answer(text, **more):
    """A finished answer, with the places and sources the real backend finds in it."""
    places = [{"id": p, "label": PLACES[p][0], "hash": PLACES[p][1]} for p in dict.fromkeys(re.findall(r"\[\[go:([^\]]+)\]\]", text))]
    titles = {p["id"]: p["title"] for p in GUIDE["parts"]}
    sources = [{"id": g, "title": titles[g]} for g in dict.fromkeys(re.findall(r"\[\[guide:([^\]]+)\]\]", text))]
    return {"role": "help", "text": text, "places": places, "sources": sources, **more}


class FakeHelp:
    def __init__(self) -> None:
        self.on, self.state, self.problem = True, "on", ""
        self.lines: list[dict] = []
        self.used = 1.24
        self.resets = int(time.time() * 1000) + 3_600_000
        self.steps: list[dict] = []          # what each next read adds to the answer
        self.script: list = []               # one entry for each question
        self.asked: list[dict] = []          # every question that was sent, refused ones too
        self.files: dict[str, dict] = {}
        self.deleted: list[str] = []
        self.refuse: dict[str, tuple[int, dict]] = {}   # "POST /api/assistant/files": (status, body)
        self.offline = False
        self.hold_parts = False
        self.held: list = []
        self.setup_step = {"id": "help", "state": "ok", "title": "Help", "help": ""}

    def attach(self, page, desk) -> None:
        """In front of a FakeDesk, which answers everything else."""
        board = desk.board
        desk.board = lambda real: {**board(real), "help": self.on and self.state != "off"}
        desk.steps.append(self.setup_step)
        page.route("**/api/assistant**", self._route)
        page.route("**/api/assistant/**", self._route)
        page.route("**/sign-in-help.md", lambda route: route.fulfill(body=SIGN_IN_HELP, content_type="text/markdown"))

    def _route(self, route) -> None:
        request, url = route.request, urlsplit(route.request.url)
        if self.offline:
            route.abort()
            return
        path, method = url.path, request.method
        if f"{method} {path}" in self.refuse:
            status, body = self.refuse[f"{method} {path}"]
            route.fulfill(status=status, json=body)
            return
        part = re.fullmatch(r"/api/assistant/files/(\w+)/(\d+)", path)
        if method == "PUT" and part:
            assert request.headers["content-type"] == "application/octet-stream"
            reply = lambda: self._part(route, part[1], int(part[2]), request.post_data_buffer or b"")  # noqa: E731
            self.held.append(reply) if self.hold_parts else reply()
            return
        status, body = self.answer(method, path, {k: v[0] for k, v in parse_qs(url.query).items()}, request.post_data_json if request.post_data else {})
        route.fulfill(status=status, json=body)

    def _part(self, route, file_id: str, number: int, data: bytes) -> None:
        row = self.files[file_id]
        assert 0 < len(data) <= LIMITS["partBytes"] and number == len(row["parts"])
        row["parts"].append(data)
        done = len(row["parts"]) == row["count"]
        if done and row.get("problem"):
            route.fulfill(status=415, json={"error": "This file can't be used.", "code": row["problem"]})
            return
        assert not done or sum(map(len, row["parts"])) == row["size"]
        route.fulfill(json={"done": done, "kind": row["kind"] if done else "", "long": done and row["name"].startswith("long")})

    def release(self) -> None:
        self.hold_parts = False
        while self.held:
            self.held.pop(0)()

    def answer(self, method: str, path: str, query: dict, body: dict):
        if (method, path) in ROUTES and "request" in ROUTES[method, path]:
            example = ROUTES[method, path]["request"]
            assert set(body) <= set(example), (path, set(body) - set(example))
        if path == "/api/assistant":
            return 200, self.view(query.get("after", ""))
        if path == "/api/assistant/messages" and method == "DELETE":
            self.lines, self.files = [], {}
            return 200, {}
        if path == "/api/assistant/messages":
            return self.question(body)
        if path == "/api/assistant/stop":
            if self.steps:
                self.steps = []
                self.lines[-1] = line(self.lines[-1]["key"], "system", code="stopped")
            return 200, {}
        if path == "/api/assistant/switch":
            self.on = body["on"]
            self.state = "on" if self.on else "switched-off"
            return 200, {"on": self.on}
        if path == "/api/assistant/guide":
            return 200, GUIDE
        if path.startswith("/api/assistant/guide/"):
            title = next((p["title"] for p in GUIDE["parts"] if p["id"] == path.rsplit("/", 1)[1]), "")
            return (200, {"title": title, "markdown": PART}) if title else (404, {"error": "This part is not in the guide."})
        if path == "/api/assistant/files":
            file_id = f"f{len(self.files) + 1}"
            count = -(-body["size"] // LIMITS["partBytes"])
            kind = "picture" if body["type"].startswith("image/") else "text" if body["type"] == "text/plain" else "document"
            self.files[file_id] = {**body, "count": count, "parts": [], "kind": kind, "problem": self.refuse.get(body["name"], "")}
            return 201, {"id": file_id, "parts": count}
        if match := re.fullmatch(r"/api/assistant/files/(\w+)", path):
            self.deleted.append(match[1])
            return 200, {}
        raise AssertionError(f"not in the contract: {method} {path}")

    def view(self, after: str) -> dict:
        if self.steps:
            self.lines[-1].update(self.steps.pop(0))
        shape = ROUTES["GET", "/api/assistant"]["responses"][0]["body"]
        lines = [x for x in self.lines if x["key"] >= after]
        given = {**shape, "state": self.state, "problem": self.problem, "messages": lines if self.state == "on" else [],
                 "busy": bool(self.lines and not self.lines[-1]["done"]), "budget": {"limitUsd": 5, "usedUsd": self.used, "resetsAt": self.resets}}
        assert set(given) == set(shape)
        return json.loads(json.dumps(given))

    def question(self, body: dict):
        self.asked.append(body)
        about = body["about"]
        example = ROUTES["POST", "/api/assistant/messages"]["request"]
        assert set(about) <= set(example["about"]) and set(about.get("error", {})) <= set(example["about"]["error"])
        assert about["screen"] in CONTRACT["enums"]["screen"]
        assert all(re.fullmatch(CONTRACT["rules"]["nameField"], about.get(k, "")) for k in ("item", "tab", "dialog", "place"))
        assert all(set(x) <= set(example["recent"][0]) for x in body.get("recent", []))
        next_ = self.script.pop(0) if self.script else [answer("Here is the answer.")]
        if isinstance(next_, tuple):
            return next_
        assert all(len(self.files[i]["parts"]) == self.files[i]["count"] for i in body["files"])
        at = max(int(time.time() * 1000), int(self.lines[-1]["key"].split("-")[0]) + 1 if self.lines else 0)
        names = [{"id": i, "name": self.files[i]["name"], "kind": self.files[i]["kind"], "gone": False} for i in body["files"]]
        self.lines += [line(f"{at}-0", "person", body["text"], files=names, about=PLACES.get(about.get("place"), [about["screen"].title()])[0]),
                       line(f"{at}-1", "help", done=False, status="thinking")]
        self.steps = [{"done": True, "status": "", "looking": "", **step} for step in next_]
        return 202, {"key": f"{at}-0"}
