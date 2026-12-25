"""Help in the browser tests: the real backend of `make crew-dev`, with a pretend Claude behind it (scripts/crew_help.py).

`will` says what Claude answers next. Every body the page sends is held against the contract
(tests/fixtures/assistant_contract.json), and `asked` keeps the questions. Only what a server cannot do
by itself is made up here: `refuse` answers in its place, and offline there is none.
"""

import base64
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

CONTRACT = json.loads((Path(__file__).resolve().parent.parent / "fixtures" / "assistant_contract.json").read_text())
ROUTES = {(r["method"], r["path"]): r for r in CONTRACT["routes"]}
PLACES, LIMITS = CONTRACT["places"], CONTRACT["limits"]


class Help:
    def __init__(self, page) -> None:
        self.page = page
        self.home = page.url.split("#")[0]
        self.asked: list[dict] = []
        self.wrong: list[str] = []
        page.on("request", self._see)

    def _see(self, request) -> None:
        path = urlsplit(request.url).path
        if not path.startswith("/api/assistant") or request.method == "GET":
            return
        known = ROUTES.get((request.method, re.sub(r"/files/[0-9a-f]{32}/\d+$", "/files/f1/0", re.sub(r"/files/[0-9a-f]{32}$", "/files/f1", re.sub(r"/listen/[0-9a-f]{32}/", "/listen/l1/", path)))))
        if not known:
            self.wrong.append(f"not in the contract: {request.method} {path}")
        elif request.method in ("POST", "PUT") and "/files/" not in path:
            body, example = request.post_data_json or {}, known.get("request") or {}
            if not set(body) <= set(example):
                self.wrong.append(f"{path} has no {set(body) - set(example)}")
            if path == "/api/assistant/messages":
                self.asked.append(body)
                error = body["about"].get("error", {})
                if not (set(body["about"]) <= set(example["about"]) and set(error) <= set(example["about"]["error"]) and body["about"]["screen"] in CONTRACT["enums"]["screen"]
                        and all(re.fullmatch(CONTRACT["rules"]["nameField"], body["about"].get(k, "")) for k in ("item", "tab", "dialog", "place"))
                        and all(set(x) <= set(example["recent"][0]) for x in body.get("recent", []))):
                    self.wrong.append(f"about: {body['about']}")

    # --- what the pretend AWS does

    def dev(self, **more) -> None:
        answer = self.page.request.post(self.home + "api/dev/help", data=more)
        assert answer.ok, answer.text()

    def will(self, *script) -> None:
        """A text is an answer; one of crew_help.ENDS is how it goes wrong; a dictionary is passed on."""
        self.dev(script=[{"say": x} if isinstance(x, str) and " " in x else x for x in script])

    def refuse(self, method: str, path: str, status: int, body: dict | None = None) -> None:
        """This answer comes instead of the server's, until `well`."""
        self.page.route(re.compile(re.escape(path) + r"(\?.*)?$"), lambda route: route.fulfill(status=status, json=body or {"error": "internal error"})
                        if route.request.method == method else route.fallback())

    def well(self, path: str) -> None:
        self.page.unroute(re.compile(re.escape(path) + r"(\?.*)?$"))

    # --- what the server has

    def state(self) -> dict:
        return self.page.request.get(self.home + "api/assistant").json()

    def had(self, question: str, text: str) -> None:
        """A question that was answered before."""
        self.will(text)
        answer = self.page.request.post(self.home + "api/assistant/messages", data={"text": question, "files": [], "about": {"screen": "agents"}})
        assert answer.status == 202, answer.text()
        while self.state()["busy"]:
            self.page.wait_for_timeout(50)

    def sent_files(self) -> list[dict]:
        """The files of the last question: name, kind, and what is in the bucket."""
        there = self.page.request.get(self.home + "api/dev/help").json()["files"]
        line = next(m for m in reversed(self.state()["messages"]) if m["role"] == "person")
        return [{**f, "data": base64.b64decode(next(v for k, v in there.items() if k.endswith("/" + f["id"])))} for f in line["files"]]

    def in_bucket(self) -> int:
        return len(self.page.request.get(self.home + "api/dev/help").json()["files"])
