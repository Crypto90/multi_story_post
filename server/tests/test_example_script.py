"""examples/post.py: the script people copy must not post twice either."""

import json
import runpy
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "examples" / "post.py"
ACCOUNT = {"id": 1, "platform": "x", "label": "Me", "status": "connected"}
PLATFORM = {"key": "x", "name": "X", "types": [
    {"key": "post", "label": "Post", "options": []}, {"key": "poll", "label": "Poll", "options": [{"key": "answers", "kind": "answers"}]},
]}


@pytest.fixture
def castwerk(monkeypatch):
    """Does what it is told, but ``lose`` of its answers never arrive."""

    class Handler(BaseHTTPRequestHandler):
        def answer(self, body) -> None:
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self.answer([PLATFORM] if self.path.endswith("platforms") else [ACCOUNT])

        def do_POST(self) -> None:
            server.last = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            server.posts.setdefault(self.headers["Idempotency-Key"], len(server.posts) + 1)
            server.lose -= 1
            if server.lose < 0:
                self.answer({"id": server.posts[self.headers["Idempotency-Key"]], "state": "scheduled", "scheduled_at": "2030-01-01T10:00:00Z", "targets": []})
            else:
                self.close_connection = True

        def log_message(self, *_args) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.posts, server.lose = {}, 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("CASTWERK_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("CASTWERK_KEY", "cw_test")
    monkeypatch.setattr("time.sleep", lambda _seconds: None)

    def run(*words: str) -> str:
        monkeypatch.setattr(sys, "argv", ["post.py", *words])
        try:
            runpy.run_path(str(SCRIPT), run_name="__main__")
        except SystemExit as end:
            return str(end.code)
        return ""

    server.run = run
    yield server
    server.shutdown()


def test_a_lost_answer_never_posts_twice(castwerk):
    castwerk.lose = 2
    assert castwerk.run("--to", "1:post", "--text", "Live now") == "" and len(castwerk.posts) == 1


def test_the_same_key_after_giving_up(castwerk):
    castwerk.lose = 100
    message = castwerk.run("--to", "1:post", "--text", "Live now")
    assert "may have been made" in message and "--key " in message
    castwerk.lose = 0
    assert castwerk.run("--to", "1:post", "--text", "Live now", "--key", message.rsplit("--key ", 1)[1]) == "" and len(castwerk.posts) == 1


def test_a_time_and_the_queue_exclude_each_other(castwerk):
    assert castwerk.run("--to", "1:post", "--text", "Hi", "--queue", "--at", "2030-01-20 18:00") == "2" and not castwerk.posts


def test_the_answers_of_a_poll(castwerk):
    assert castwerk.run("--to", "1:poll", "--text", "Friday?", "--option", "answers=Yes, please", "--option", "answers=No") == ""
    assert castwerk.last["targets"][0]["options"] == {"answers": ["Yes, please", "No"]} and castwerk.last["text"] == "Friday?"
