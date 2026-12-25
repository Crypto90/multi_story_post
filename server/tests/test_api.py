"""The real application with its scheduler, real files and a fake platform. Nothing leaves the machine."""

import asyncio
import json
import re
from collections import Counter
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
import websockets
from fastapi.routing import APIRoute
from pdfs import LOCKED, PLAIN

from castwerk import app as app_module
from castwerk import clock
from castwerk.app import COOKIE, OPEN_PATHS, create_app
from castwerk.browser import BrowserBusy, Session
from castwerk.config import Config
from castwerk.media import MediaRule
from castwerk.platforms import DRIVERS
from castwerk.platforms.base import (
    Driver,
    DriverError,
    NeedsLogin,
    Option,
    Platform,
    PostType,
    Rejected,
    Result,
)

PASSWORD = "correct horse battery"
SECRET = "123456:ABCdef-ghiJKLmnoPQRstuVWXyz_0123456789"
HEADER = {"X-Castwerk": "1"}


# ---------------------------------------------------------------- the platforms


class Fake:
    """Two platforms: “fake” takes a token, “web” would be a website."""

    def __init__(self) -> None:
        self.calls: list = []
        self.behave = self.succeed
        self.check = self.accept

    @staticmethod
    async def succeed(job):
        job.commit()
        return Result("https://fake.example/1")

    @staticmethod
    async def accept(secrets, _options):
        return "handle-of-" + secrets["token"][:3]

    async def publish(self, job):
        self.calls.append(job)
        return await self.behave(job)

    async def verify(self, secrets, options):
        return await self.check(secrets, options)


@pytest.fixture
def fake(monkeypatch):
    fake = Fake()
    types = (
        PostType("post", "Post", MediaRule(max_count=3), max_text=100, options=(
            Option("tone", "Tone", kind="select", choices=(("loud", "Loud"), ("quiet", "Quiet"))),
            Option("title", "Title", max_length=20),
        )),
        PostType("clip", "Clip", MediaRule(kinds=("video",), min_count=1), options=(Option("title", "Title", required=True),)),
    )
    common = {"color": "#000000", "types": types, "risk": "low", "risk_note": "", "daily_limit": 0, "min_gap_minutes": 0}
    token = Platform(key="fake", name="Fake", method="token", credentials=(Option("token", "Token", required=True),), **common)
    web = Platform(key="web", name="Web", method="browser", login_url="https://web.example/login", login_cookies=(("web.example", "session"),), **common)
    monkeypatch.setitem(DRIVERS, "fake", Driver(token, fake.publish, fake.verify))
    monkeypatch.setitem(DRIVERS, "web", Driver(web, fake.publish))
    return fake


# ---------------------------------------------------------------- the server


@asynccontextmanager
async def running(config: Config):
    """The application with its lifespan, and a client that behaves like the web interface."""
    app = create_app(config)
    transport = httpx.ASGITransport(app, raise_app_exceptions=False, client=("192.168.1.2", 1))
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://castwerk.local", headers=HEADER) as client:
        client.app, client.db, client.publisher = app, app.state.db, app.state.publisher
        yield client


@pytest.fixture
async def guest(config, fake):
    (config.web_dir / "assets").mkdir(parents=True)
    (config.web_dir / "index.html").write_text("<title>Castwerk</title>")
    (config.web_dir / "assets" / "app.js").write_text("1")
    async with running(config) as client:
        yield client


@pytest.fixture
async def client(guest):
    guest.db.set_setting("password", app_module.hash_password(PASSWORD))
    guest.cookies.set(COOKIE, app_module.Sessions(guest.db).create())
    return guest


async def ok(reply) -> dict | list:
    reply = await reply
    assert reply.status_code == 200, reply.text
    return reply.json()


async def refused(reply, status: int, words: str = "") -> None:
    reply = await reply
    assert reply.status_code == status and words in reply.json()["detail"], reply.text


async def add_account(client, label="Main", platform="fake", **more) -> int:
    secrets = {"token": SECRET} if platform == "fake" else {}
    return (await ok(client.post("/api/accounts", json={"brand_id": 1, "platform": platform, "label": label, "secrets": secrets, **more})))["id"]


def body(*accounts: int, action: str = "now", text: str = "Hello", **more) -> dict:
    return {"brand_id": 1, "text": text, "action": action, "targets": [{"account_id": account, "post_type": "post"} for account in accounts], **more}


def at(**later) -> str:
    return clock.iso(clock.now() + timedelta(**later))


async def until(condition, seconds: float = 5) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


async def finished(client, post: dict) -> dict:
    """Wait until the publisher is done with a post."""
    await until(lambda: not client.db.one("SELECT id FROM targets WHERE post_id=? AND status IN ('queued','running')", post["id"]))
    return await ok(client.get(f"/api/posts/{post['id']}"))


# ---------------------------------------------------------------- signing in


async def test_first_visit(guest):
    assert await ok(guest.get("/api/state")) == {"setup": True, "signed_in": False, "language": ""}
    await refused(guest.post("/api/setup", json={"password": "short"}), 422, "at least 10")
    reply = await guest.post("/api/setup", json={"password": PASSWORD})
    cookie = reply.headers["set-cookie"].lower()
    assert reply.status_code == 200 and "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie and "secure" not in cookie
    state = await ok(guest.get("/api/state"))
    assert state["signed_in"] and not state["setup"] and state["version"]
    assert [brand["name"] for brand in await ok(guest.get("/api/brands"))] == ["My brand"]
    await refused(guest.post("/api/setup", json={"password": "another password"}), 409)


async def test_only_one_of_many_can_set_the_password(guest):
    replies = await asyncio.gather(*(guest.post("/api/setup", json={"password": f"password number {n}"}) for n in range(4)))
    assert sorted(reply.status_code for reply in replies) == [200, 409, 409, 409]


async def test_cookie_over_https(config, fake):
    config.secure_cookie = True
    async with running(config) as client:
        assert "secure" in (await client.post("/api/setup", json={"password": PASSWORD})).headers["set-cookie"].lower()


async def test_password_from_the_environment(config, fake):
    config.password = PASSWORD
    async with running(config) as client:
        assert (await ok(client.get("/api/state")))["setup"] is False
        await refused(client.post("/api/setup", json={"password": "taken over by me"}), 409)
        await ok(client.post("/api/login", json={"password": PASSWORD}))
        assert await ok(client.get("/api/brands"))  # there is something to start with
        await refused(client.post("/api/password", json={"current": PASSWORD, "password": "x" * 12}), 409, "CASTWERK_PASSWORD")
        cookies = dict(client.cookies)
    async with running(config) as client:
        client.cookies.update(cookies)
        assert (await ok(client.get("/api/state")))["signed_in"]  # a restart signs nobody out
    config.password = "a new password"
    async with running(config) as client:
        client.cookies.update(cookies)
        await refused(client.get("/api/brands"), 401)
        await ok(client.post("/api/login", json={"password": "a new password"}))


async def test_login_limit(client, monkeypatch):
    client.cookies.clear()
    monkeypatch.setattr(app_module, "check_password", lambda given, _stored: given == PASSWORD)  # the real one takes its time on purpose
    for _ in range(7):
        await refused(client.post("/api/login", json={"password": "guess"}), 401)
    await ok(client.post("/api/login", json={"password": PASSWORD}))  # a success starts the count again
    for _ in range(8):
        await refused(client.post("/api/login", json={"password": "guess"}), 401)
    await refused(client.post("/api/login", json={"password": PASSWORD}), 429, "five minutes")
    later = app_module.Sessions.attempt.__globals__["time"]
    now = later.monotonic()
    monkeypatch.setattr("castwerk.vault.time", SimpleNamespace(monotonic=lambda: now + 301))
    await ok(client.post("/api/login", json={"password": PASSWORD}))


async def test_parallel_guesses_are_counted_too(client):
    client.cookies.clear()
    replies = await asyncio.gather(*(client.post("/api/login", json={"password": f"guess {n}"}) for n in range(20)))
    assert Counter(reply.status_code for reply in replies) == {401: 8, 429: 12}


async def test_change_password(client):
    stolen = dict(client.cookies)
    await refused(client.post("/api/password", json={"current": "wrong", "password": "a new password"}), 403)
    await refused(client.post("/api/password", json={"current": PASSWORD, "password": "short"}), 422)
    await ok(client.post("/api/password", json={"current": PASSWORD, "password": "a new password"}))
    assert await ok(client.get("/api/brands"))
    client.cookies.clear()
    client.cookies.update(stolen)
    await refused(client.get("/api/brands"), 401)
    await refused(client.post("/api/login", json={"password": PASSWORD}), 401)
    await ok(client.post("/api/login", json={"password": "a new password"}))


async def test_logout(client):
    cookies = dict(client.cookies)
    await ok(client.post("/api/logout"))
    client.cookies.update(cookies)
    await refused(client.get("/api/brands"), 401)


async def test_an_old_session_ends(client):
    client.db.run("UPDATE sessions SET expires_at=?", at(seconds=-1))
    await refused(client.get("/api/brands"), 401)


# ---------------------------------------------------------------- the guard


def routes(app):
    """Every method and path of the API, with 1 for each number in it."""
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/api/"):
            for method in route.methods:
                yield method, re.sub(r"\{mode\}", "assist", re.sub(r"\{\w+_id\}|\{name\}", "1", route.path))


async def test_nothing_without_a_session(guest):
    found = [entry for entry in routes(guest.app) if entry[1] not in OPEN_PATHS]
    assert len(found) > 40
    for cookies in ({}, {COOKIE: "guess"}, {COOKIE: ""}):
        guest.cookies.clear()
        guest.cookies.update(cookies)
        for method, path in found:
            await refused(guest.request(method, path), 401, "sign in")
            for host in ("castwerk.local/login?", "x/api/health#", "a@b", ""):  # a strange name must not lead around the guard
                assert (await guest.request(method, path, headers={"Host": host})).status_code == 401
    for path in ("//api/brands", "/API/brands", "/api/brands/", "/%61pi/brands", "/api%2Fbrands", "/api/health/../brands"):
        reply = await guest.get(path)
        assert "My brand" not in reply.text


async def test_other_websites_cannot_act_for_the_user(client):
    found = [entry for entry in routes(client.app) if entry[0] != "GET"]
    for headers in ({}, {"X-Castwerk": "0"}):
        async with httpx.AsyncClient(transport=client._transport, base_url="http://castwerk.local", cookies=client.cookies, headers=headers) as foreign:
            for method, path in found:
                await refused(foreign.request(method, path), 403, "X-Castwerk")
            assert (await foreign.options("/api/brands")).status_code == 403


async def test_security_headers(client):
    for path in ("/", "/api/brands", "/api/nothing", "/assets/app.js"):
        headers = (await client.get(path)).headers
        assert headers["x-content-type-options"] == "nosniff" and headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in headers["content-security-policy"]


# ---------------------------------------------------------------- the web interface


async def raw(port: int, target: str) -> bytes:
    """A request exactly as written: normal clients tidy up a path before they send it."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET {target} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode())
    answer = await reader.read()
    writer.close()
    return answer


@asynccontextmanager
async def listening(app):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="off", timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.serve())
    await until(lambda: server.started)
    try:
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        await task


async def test_interface(client):
    for path in ("/", "/calendar", "/posts/5", "/index.html"):
        assert "Castwerk" in (await client.get(path)).text
    script = await client.get("/assets/app.js")
    assert script.text == "1" and "immutable" in script.headers["cache-control"] and "javascript" in script.headers["content-type"]
    assert (await client.get("/api/nothing")).status_code == 404


async def test_no_way_out_of_the_web_folder(guest, config):
    (config.web_dir.parent / "outside.txt").write_text("LEAK")
    (config.web_dir.parent / "web-private").mkdir()
    (config.web_dir.parent / "web-private" / "outside.txt").write_text("LEAK")
    async with listening(guest.app) as port:
        for path in (
            "/../outside.txt", "/..%2foutside.txt", "/%2e%2e/outside.txt", "/%2e%2e%2foutside.txt", "/assets/../../outside.txt", "/..%5coutside.txt",
            "/../web-private/outside.txt", f"/{config.web_dir.parent}/outside.txt", f"//{config.web_dir.parent}/outside.txt",
            "/../data/castwerk.db", "/../data/secret.key",
            "/....//outside.txt", "/%00", "/a%00b", "/" + "a" * 5000, "/%ff%fe", "/\\..\\outside.txt",
        ):
            answer = await raw(port, path)
            assert answer[9:12] in (b"200", b"404", b"400") and b"LEAK" not in answer and b"SQLite" not in answer, path


async def test_interface_is_missing(config, fake):
    async with running(config) as client:
        assert "npm run build" in (await client.get("/")).text


# ---------------------------------------------------------------- nothing odd gives a 500


NASTY = [
    "null", '""', '" "', "-1", "0", "1", "true", "1e30", "1e400", "NaN", "-Infinity", "9" * 40, "[]", "[[]]", "[{}]", "[null]", "{}", '{"a":{"b":NaN}}',
    '"\\ud800"', '{"\\ud800":"\\udfff"}', '"\\u0000"', json.dumps("x" * 70_000), '"0001-01-01T00:00:00+14:00"', '"9999-12-31T23:59:59-14:00"', '"2027-01-01"',
    '{"text":5}', '{"media":7}', '{"media":[[1]]}', '{"media":["a"]}', '{"alt":[1]}', '{"title":[]}', '{"tone":{}}', '{"tone":[]}', '{"link":"javascript:alert(1)"}',
    '{"mode":"sudo"}', '{"daily_limit":"many"}', '{"min_gap_minutes":1e300}', "[" * 3000,
]


async def test_garbage_is_refused(client):
    account = await add_account(client)
    post = await ok(client.post("/api/posts", json=body(account, action="draft")))
    target = post["targets"][0]["id"]
    one = {"account_id": account, "post_type": "post", "options": {}}
    brand, login = {"name": "B", "color": "#ffffff"}, {"brand_id": 1, "label": "l", "options": {}, "secrets": {"token": "abcdef"}}
    draft = {**body(account, action="draft"), "title": "", "link": "", "media": [], "scheduled_at": None, "timezone": "UTC", "repeat": "", "repeat_until": None}
    valid = [
        ("PUT", "/api/settings", {"grace_minutes": 5, "timezone": "UTC", "notify_url": "", "notify_on": "all", "cache_gb": 1, "pause": False}),
        ("POST", "/api/brands", brand),
        ("PUT", "/api/brands/1", brand),
        ("PUT", "/api/brands/1/slots", {"slots": [{"weekday": 1, "time": "10:00"}]}),
        ("POST", "/api/snippets", {"brand_id": 1, "name": "n", "text": "t"}),
        ("POST", "/api/accounts", {**login, "platform": "fake"}),
        ("PATCH", f"/api/accounts/{account}", login),
        ("POST", "/api/check", {"text": "", "title": "", "link": "", "media": [], "targets": [one]}),
        ("POST", "/api/posts", draft),
        ("PUT", f"/api/posts/{post['id']}", {**draft, "action": "schedule", "scheduled_at": at(days=1), "repeat": "daily", "repeat_until": at(days=9)}),
        ("POST", f"/api/posts/{post['id']}/move", {"scheduled_at": at(days=1)}),
        ("POST", f"/api/targets/{target}/confirm", {"posted": False, "url": ""}),
        ("POST", "/api/phone/touch", {"kind": "tap", "x": 0, "y": 0, "x2": 0, "y2": 0, "text": ""}),
        ("PUT", "/api/phone", {"address": "", "pair_address": "", "code": ""}),
    ]
    seen = Counter()
    for method, path, fields in valid:
        variants = [text.encode() for text in NASTY]
        for key in fields:
            rest = {name: value for name, value in fields.items() if name != key}
            variants += [f'{{"{key}":{nasty},{json.dumps(rest)[1:]}'.encode() for nasty in NASTY]
        if "targets" in fields:
            for key in one:
                rest = {name: value for name, value in one.items() if name != key}
                variants += [json.dumps({**fields, "targets": ["#"]}).replace('"#"', f'{{"{key}":{nasty},{json.dumps(rest)[1:]}').encode() for nasty in NASTY]
        for content in variants:
            reply = await client.request(method, path, content=content, headers={"Content-Type": "application/json"})
            assert reply.status_code in (200, 400, 404, 409, 422, 502), f"{method} {path} {content[:200]} -> {reply.status_code} {reply.text}"
            json.loads(reply.text, parse_constant=lambda name: pytest.fail(f"{name} is not JSON"))
            if reply.status_code != 200:
                assert isinstance(reply.json()["detail"], str)
            seen[reply.status_code] += 1
    assert seen[422] > 1000
    for path in ("/api/accounts", "/api/posts", "/api/brands", "/api/settings", "/api/platforms"):
        await ok(client.get(path))  # whatever was accepted can still be shown


@pytest.mark.parametrize("options", [
    {"phone": 5}, {"phone": "-e"}, {"phone": "1.2.3.4; reboot"}, {"max_text": "²"}, {"max_text": "9" * 5000}, {"max_text": 1.5}, {"max_text": []},
    {"min_gap_minutes": -1}, {"daily_limit": 10**9}, {"daily_limit": True}, {"fit": "stretch"},
])
async def test_account_options_that_would_break_later(client, options):
    account = await add_account(client)
    await refused(client.patch(f"/api/accounts/{account}", json={"options": options}), 422, f"options.{next(iter(options))}")


@pytest.mark.parametrize("path", [
    "/api/posts?start=yesterday", "/api/posts?end=9999-12-31T23:59:59-14:00", "/api/posts?limit=x", f"/api/posts?limit={9**40}",
    "/api/posts/-1", f"/api/posts/{9**40}", "/api/posts/x", f"/api/media?before={9**40}", "/api/media?before=x", "/api/media/99/file",
    f"/api/media/{9**40}/thumb", "/api/targets/99/log", "/api/shots/x", "/api/shots/%00", "/api/shots/" + "a" * 3000,
])
async def test_strange_addresses(client, path):
    assert (await client.get(path)).status_code in (200, 404, 422)


async def test_strange_targets(client):
    for action, status in (("retry", 404), ("cancel", 404), ("rehearse", 404), ("assist", 404), ("publish", 422)):
        assert (await client.post(f"/api/targets/99/{action}")).status_code == status


async def test_validation_errors_do_not_repeat_the_input(guest):
    reply = await guest.post("/api/setup", json={"password": "my secret " * 100})
    assert reply.status_code == 422 and "my secret" not in reply.text and reply.json()["detail"].startswith("password: ")


# ---------------------------------------------------------------- settings, brands, slots


async def test_settings(client):
    changed = await ok(client.put("/api/settings", json={"timezone": "America/New_York", "notify_url": "https://ntfy.example/x"}))
    assert changed["timezone"] == "America/New_York" and changed["grace_minutes"] == 90
    await refused(client.put("/api/settings", json={"timezone": "Mars/Base"}), 422, "unknown time zone")
    await refused(client.put("/api/settings", json={"notify_url": "file:///etc/passwd"}), 422)
    assert await ok(client.get("/api/settings")) == changed


async def test_brands(client):
    second = (await ok(client.post("/api/brands", json={"name": "  Second  ", "color": "#123456"})))
    assert second["name"] == "Second"
    account = await add_account(client, brand_id=second["id"])
    planned = await ok(client.post("/api/posts", json={**body(account, action="schedule", scheduled_at=at(days=1)), "brand_id": second["id"]}))
    await refused(client.delete(f"/api/brands/{second['id']}"), 409, "accounts of this brand")
    await ok(client.patch(f"/api/accounts/{account}", json={"brand_id": 1}))
    await refused(client.delete(f"/api/brands/{second['id']}"), 409, "planned posts")
    await ok(client.delete(f"/api/posts/{planned['id']}"))
    await ok(client.delete(f"/api/brands/{second['id']}"))
    await refused(client.delete("/api/brands/1"), 409, "at least one")


async def test_slots(client):
    for slot in ({"weekday": 7, "time": "10:00"}, {"weekday": 1, "time": "24:00"}, {"weekday": "1", "time": "10:00"}, {"weekday": 1, "time": "9:00"}, {"weekday": 1}, {}):
        await refused(client.put("/api/brands/1/slots", json={"slots": [slot]}), 422)
    await ok(client.put("/api/brands/1/slots", json={"slots": [{"weekday": 6, "time": "10:00"}, {"weekday": 0, "time": "09:30"}, {"weekday": 0, "time": "09:30"}]}))
    assert (await ok(client.get("/api/brands")))[0]["slots"] == [{"weekday": 0, "time": "09:30"}, {"weekday": 6, "time": "10:00"}]


async def test_queue_takes_the_next_free_slot(client):
    account = await add_account(client)
    await refused(client.post("/api/posts", json=body(account, action="queue")), 409, "no posting times")
    await ok(client.put("/api/brands/1/slots", json={"slots": [{"weekday": day, "time": "12:00"} for day in range(7)]}))
    posts = [await ok(client.post("/api/posts", json=body(account, action="queue", timezone="Europe/Berlin"))) for _ in range(3)]
    times = [clock.parse(post["scheduled_at"]).astimezone(clock.zone("Europe/Berlin")) for post in posts]
    assert [time.strftime("%H:%M") for time in times] == ["12:00"] * 3 and len({time.date() for time in times}) == 3
    again = await ok(client.put(f"/api/posts/{posts[0]['id']}", json=body(account, action="queue", timezone="Europe/Berlin", text="Edited")))
    assert again["scheduled_at"] == posts[0]["scheduled_at"]  # its own place counts as free


async def test_snippets(client):
    await refused(client.post("/api/snippets", json={"brand_id": 9, "name": "a", "text": "b"}), 404)
    snippet = await ok(client.post("/api/snippets", json={"brand_id": 1, "name": "Tags", "text": "#a #b"}))
    assert (await ok(client.get("/api/brands")))[0]["snippets"][0]["text"] == "#a #b"
    await ok(client.delete(f"/api/snippets/{snippet['id']}"))


# ---------------------------------------------------------------- accounts


async def test_several_accounts_of_one_platform(client, fake):
    first, second = await add_account(client, "First", options={"tone": "loud"}), await add_account(client, "Second", secrets={"token": "another token"})
    post = await ok(client.post("/api/posts", json={"brand_id": 1, "text": "For all", "action": "now", "targets": [
        {"account_id": first, "post_type": "post"}, {"account_id": second, "post_type": "post", "options": {"text": "Only for the second", "tone": "quiet"}},
    ]}))
    post = await finished(client, post)
    assert post["state"] == "done" and [target["status"] for target in post["targets"]] == ["done", "done"]
    jobs = {job.account["label"]: job for job in fake.calls}
    assert (jobs["First"].text, jobs["First"].secrets["token"], jobs["First"].options["tone"]) == ("For all", SECRET, "loud")
    assert (jobs["Second"].text, jobs["Second"].secrets["token"], jobs["Second"].options["tone"]) == ("Only for the second", "another token", "quiet")


async def test_one_account_can_get_two_kinds_but_not_the_same_twice(client):
    account = await add_account(client)
    twice = body(account, account, action="draft")
    await refused(client.post("/api/posts", json=twice), 422, "twice")
    twice["targets"][1]["post_type"] = "clip"
    assert len((await ok(client.post("/api/posts", json=twice)))["targets"]) == 2


async def test_adding_accounts(client, fake):
    await refused(client.post("/api/accounts", json={"brand_id": 1, "platform": "myspace", "label": "x"}), 422, "unknown platform")
    await refused(client.post("/api/accounts", json={"brand_id": 9, "platform": "fake", "label": "x"}), 404)
    await refused(client.post("/api/accounts", json={"brand_id": 1, "platform": "fake", "label": "x", "secrets": {"token": "  "}}), 422, "missing: Token")
    await refused(client.post("/api/accounts", json={"brand_id": 1, "platform": "web", "label": "   "}), 422)
    account = await add_account(client, "  Main  ")
    shown = (await ok(client.get("/api/accounts")))[0]
    assert (shown["id"], shown["label"], shown["status"], shown["handle"], shown["has_secrets"]) == (account, "Main", "connected", "handle-of-123", True)


@pytest.mark.parametrize(("error", "note"), [
    (NeedsLogin("token revoked"), "token revoked"), (DriverError("cannot be reached"), "cannot be reached"), (KeyError("id"), "KeyError"),
])
async def test_an_account_that_cannot_be_checked(client, fake, error, note):
    async def fail(_secrets, _options):
        raise error

    fake.check = fail
    account = await add_account(client)
    shown = (await ok(client.get("/api/accounts")))[0]
    assert shown["id"] == account and shown["status"] != "connected" and note in shown["status_note"]


async def test_changing_credentials(client):
    account = await add_account(client)
    await ok(client.patch(f"/api/accounts/{account}", json={"label": "New"}))
    await ok(client.patch(f"/api/accounts/{account}", json={"secrets": {"token": " "}}))  # an empty field means unchanged
    row = client.db.one("SELECT * FROM accounts")
    assert row["label"] == "New" and client.app.state.vault.open(row["secrets"]) == {"token": SECRET}
    await ok(client.patch(f"/api/accounts/{account}", json={"secrets": {"token": "fresh token"}}))
    assert (await ok(client.get("/api/accounts")))[0]["handle"] == "handle-of-fre"


async def test_credentials_never_come_back(client, fake, config):
    """Not in any answer, not in the log of a post, not in the database file."""
    account = await add_account(client)

    async def fail(_job):
        raise RuntimeError(f"Client error '401' for url 'https://api.fake.example/bot{SECRET}/send'")

    fake.behave = fail
    await ok(client.post("/api/posts", json=body(account)))
    await until(lambda: client.db.one("SELECT error FROM targets")["error"])
    target = client.db.one("SELECT * FROM targets")
    assert "Client error '401'" in target["error"] and "•••" in target["error"]
    for method, path in routes(client.app):
        if method == "GET" and path != "/api/events":
            reply = await client.get(path)
            assert SECRET not in reply.text and SECRET.split(":")[1] not in reply.text, path
    for reply in (await client.post(f"/api/accounts/{account}/check"), await client.patch(f"/api/accounts/{account}", json={"secrets": {"token": SECRET}})):
        assert reply.status_code == 200 and SECRET not in reply.text and "secrets" not in reply.json()
    for file in config.data_dir.glob("castwerk.db*"):
        assert SECRET.encode() not in file.read_bytes()


async def test_private_files(client, config):
    await add_account(client)
    for path in (config.data_dir, config.data_dir / "secret.key"):
        assert not path.stat().st_mode & 0o077


async def test_deleting_an_account(client, fake, config):
    account, other = await add_account(client), await add_account(client, "Other")
    (config.profiles_dir / str(account)).mkdir()
    started, go_on = asyncio.Event(), asyncio.Event()

    async def slow(job):
        started.set()
        await go_on.wait()
        return await fake.succeed(job)

    fake.behave = slow
    post = await ok(client.post("/api/posts", json=body(account)))
    await started.wait()
    await refused(client.delete(f"/api/accounts/{account}"), 409, "in use")
    go_on.set()
    await finished(client, post)
    planned = await ok(client.post("/api/posts", json=body(account, other, action="schedule", scheduled_at=at(days=1))))
    await until(lambda: not client.publisher._busy_accounts)
    await ok(client.delete(f"/api/accounts/{account}"))
    assert not (config.profiles_dir / str(account)).exists()
    assert [target["account_id"] for target in (await ok(client.get(f"/api/posts/{planned['id']}")))["targets"]] == [other]


async def test_browser_accounts_without_a_browser(client, config):
    account = await add_account(client, platform="web")
    config.chromium = ""
    client.app.state.browsers.available = lambda: False
    await refused(client.post(f"/api/accounts/{account}/window"), 503, "container image")
    await refused(client.post(f"/api/accounts/{await add_account(client)}/window"), 409, "needs no browser")
    assert (await ok(client.post(f"/api/accounts/{account}/check")))["status"] == "needs_login"


# ---------------------------------------------------------------- media


async def upload(client, name: str, content, status: int = 200) -> dict:
    reply = await client.post("/api/media", params={"name": name}, content=content)
    assert reply.status_code == status, reply.text
    return reply.json()


async def test_upload(client, samples, config):
    async def chunks():
        content = (samples / "wide.mp4").read_bytes()
        for start in range(0, len(content), 4096):
            yield content[start:start + 4096]

    item = await upload(client, "C:\\Videos\\../My clip.MP4", chunks())
    assert (item["name"], item["kind"], item["width"], item["height"], item["has_audio"]) == ("My clip.MP4", "video", 640, 360, 1)
    assert "file" not in item and "sha256" not in item
    original = await client.get(f"/api/media/{item['id']}/file")
    assert original.content == (samples / "wide.mp4").read_bytes() and original.headers["content-type"] == "video/mp4"
    assert (await client.get(f"/api/media/{item['id']}/file", headers={"Range": "bytes=0-9"})).status_code == 206  # seeking in the preview
    thumbs = await asyncio.gather(*(client.get(f"/api/media/{item['id']}/thumb") for _ in range(4)))
    assert {reply.status_code for reply in thumbs} == {200} and thumbs[0].content[:2] == b"\xff\xd8"
    assert [entry["id"] for entry in await ok(client.get("/api/media"))] == [item["id"]]
    await ok(client.delete(f"/api/media/{item['id']}"))
    assert not list(config.media_dir.iterdir()) and not list(config.cache_dir.iterdir())


@pytest.mark.parametrize(("name", "status"), [
    ("evil.html", 415), ("evil.svg", 415), ("noextension", 415), ("..", 415), ("", 415), (".jpg", 415), ("a.jpg.exe", 415), ("text.jpg", 422), ("text.mp4", 422),
])
async def test_only_media_is_kept(client, config, name, status):
    await upload(client, name, b"<script>alert(1)</script>", status)
    assert not list(config.media_dir.iterdir()) and not await ok(client.get("/api/media"))


async def test_empty_upload(client, config):
    assert "empty" in (await upload(client, "a.jpg", b"", 422))["detail"]
    assert not list(config.media_dir.iterdir())


async def test_wrong_extension(client, samples, config):
    await upload(client, "video.jpg", (samples / "wide.mp4").read_bytes(), 422)
    item = await upload(client, "really a png.jpg", (samples / "square.png").read_bytes())
    assert item["mime"] == "image/png" and [file.suffix for file in config.media_dir.iterdir()] == [".png"]


async def test_very_long_name(client, samples):
    item = await upload(client, "Heute live " * 40 + ".png", (samples / "square.png").read_bytes())
    assert len(item["name"]) <= 200 and item["name"].endswith(".png")


async def test_too_big(client, config):
    config.max_upload_mb, sent = 1, 0

    async def endless():
        nonlocal sent
        while True:
            sent += 1
            yield b"x" * 65536

    assert "up to 1 MB" in (await upload(client, "a.mp4", endless(), 413))["detail"]
    assert sent < 25 and not list(config.media_dir.iterdir())


async def test_disk_full(client, config, monkeypatch):
    real = asyncio.to_thread

    async def full(function, *args):
        if getattr(function, "__name__", "") == "write":
            raise OSError(28, "No space left on device")
        return await real(function, *args)

    monkeypatch.setattr(app_module.asyncio, "to_thread", full)
    assert "No space left" in (await upload(client, "a.mp4", b"x", 507))["detail"]
    assert not list(config.media_dir.iterdir())


async def test_upload_that_breaks_off(client, config):
    async with listening(client.app) as port:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        head = f"POST /api/media?name=a.mp4 HTTP/1.1\r\nHost: x\r\nX-Castwerk: 1\r\nCookie: {COOKIE}={client.cookies[COOKIE]}\r\nContent-Length: 99999"
        writer.write(f"{head}\r\n\r\nabc".encode())
        await writer.drain()
        await until(lambda: list(config.media_dir.iterdir()))
        writer.close()
        await until(lambda: not list(config.media_dir.iterdir()))
        assert await reader.read() == b""


async def test_media_in_use_stays(client, samples):
    account = await add_account(client)
    everywhere, override = [(await upload(client, f"{n}.png", (samples / "square.png").read_bytes()))["id"] for n in range(2)]
    plan = body(account, action="schedule", scheduled_at=at(days=1), media=[everywhere])
    plan["targets"][0]["options"] = {"media": [override]}
    post = await ok(client.post("/api/posts", json=plan))
    for item in (everywhere, override):
        await refused(client.delete(f"/api/media/{item}"), 409, "still uses")
    await ok(client.delete(f"/api/posts/{post['id']}"))
    for item in (everywhere, override):
        await ok(client.delete(f"/api/media/{item}"))


async def test_screenshots(client, config):
    name = "0123456789abcdef01234567.jpg"
    (config.shots_dir / name).write_bytes(b"picture")
    assert (await client.get(f"/api/shots/{name}")).content == b"picture"
    async with listening(client.app) as port:
        for path in ("..%2fcastwerk.db", "%2e%2e%2fsecret.key", f"..%2fscreenshots%2f{name}", f"{name}%0a", f"{name}%00"):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(f"GET /api/shots/{path} HTTP/1.1\r\nHost: x\r\nConnection: close\r\nCookie: {COOKIE}={client.cookies[COOKIE]}\r\n\r\n".encode())
            assert (await reader.read())[9:12] == b"404", path
            writer.close()


# ---------------------------------------------------------------- planning


async def test_schedule(client, fake):
    account = await add_account(client)
    for bad, words in ((None, "choose a date"), (at(hours=-1), "in the past"), ("soon", "not a valid time")):
        await refused(client.post("/api/posts", json=body(account, action="schedule", scheduled_at=bad)), 422, words)
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at="2030-07-01T18:00+02:00", timezone="Europe/Berlin", repeat="monthly")))
    assert (post["scheduled_at"], post["state"], post["repeat_day"]) == ("2030-07-01T16:00:00Z", "scheduled", 1)
    assert [target["status"] for target in post["targets"]] == ["queued"] and not fake.calls
    assert [entry["id"] for entry in await ok(client.get("/api/posts", params={"start": "2030-07-01T00:00:00Z", "end": "2030-08-01T00:00:00Z"}))] == [post["id"]]
    assert await ok(client.get("/api/posts", params={"start": "2030-08-01T00:00:00Z"})) == []


async def test_a_post_with_problems_is_only_saved_as_draft(client):
    account = await add_account(client)
    for bad, words in (
        (body(account, text="x" * 101), "Main: the text is 1 characters too long"), (body(account, text="  "), "the post is empty"), (body(), "at least one account"),
        (body(account, media=[99]), "deleted"), (body(99), "not found"), ({**body(account), "brand_id": 9}, "not found"),
        ({**body(account), "targets": [{"account_id": account, "post_type": "poem"}]}, "does not exist"),
        ({**body(account), "targets": [{"account_id": account, "post_type": "post", "options": {"tone": "angry"}}]}, "not a valid choice"),
        ({**body(account), "targets": [{"account_id": account, "post_type": "post", "options": {"link": "javascript:alert(1)"}}]}, "https://"),
        ({**body(account), "targets": [{"account_id": account, "post_type": "post", "options": {"mode": "assist"}}]}, "no button you could press"),
        ({**body(account), "title": "  ", "targets": [{"account_id": account, "post_type": "clip"}]}, "Title is missing"),
    ):
        reply = await client.post("/api/posts", json=bad)
        assert reply.status_code in (404, 422) and words in reply.json()["detail"], reply.text
    assert not client.db.one("SELECT id FROM posts")
    draft = await ok(client.post("/api/posts", json=body(account, action="draft", text="x" * 101)))
    assert draft["state"] == "draft" and draft["targets"][0]["status"] == "draft" and draft["targets"][0]["due_at"] is None


async def test_live_check(client):
    first, second = await add_account(client), await add_account(client, platform="web")
    found = await ok(client.post("/api/check", json={"text": "x" * 105, "link": "htt", "targets": [
        {"account_id": first, "post_type": "post", "options": {"text": "short", "link": "https://a.example"}}, {"account_id": second, "post_type": "post"},
    ]}))
    assert found[0]["errors"] == [] and len(found[1]["errors"]) == 2 and found[1]["notes"] == ["sign in to this account first"]
    await refused(client.post("/api/check", json={"targets": [{"account_id": 99, "post_type": "post"}]}), 404)


@pytest.mark.parametrize("link", ["twitch", "htt", "https://"])
async def test_a_link_that_is_being_typed_for_one_account(client, link):
    """The editor asks after every pause in typing. One unfinished link must not hide what is wrong elsewhere."""
    first, second = await add_account(client), await add_account(client, platform="web")
    ask = {"text": "Hi", "targets": [{"account_id": first, "post_type": "post", "options": {"link": link}}, {"account_id": second, "post_type": "nope"}]}
    found = await ok(client.post("/api/check", json=ask))
    assert "https://" in found[0]["errors"][0] and found[1]["errors"]
    await refused(client.post("/api/posts", json={**ask, "action": "now"}), 422, "https://")
    ask["targets"][0]["options"] = {"link": 5}
    await refused(client.post("/api/check", json=ask), 422)


async def test_an_upload_that_is_stopped(client, config, caplog):
    """The browser closes the connection in the middle. That is no crash, and nothing stays behind."""
    app = client._transport.app
    parts = iter([{"type": "http.request", "body": b"x" * 1000, "more_body": True}, {"type": "http.disconnect"}])
    sent = []

    async def receive():
        return next(parts, {"type": "http.disconnect"})

    async def send(message):
        sent.append(message)

    headers = [(b"host", b"castwerk.local"), (b"x-castwerk", b"1"), (b"cookie", "; ".join(f"{k}={v}" for k, v in client.cookies.items()).encode())]
    await app({"type": "http", "method": "POST", "path": "/api/media", "raw_path": b"/api/media", "query_string": b"name=a.mp4", "headers": headers,
               "http_version": "1.1", "scheme": "http", "server": ("castwerk.local", 80), "client": ("127.0.0.1", 1), "root_path": ""}, receive, send)
    assert not list(config.media_dir.iterdir())
    assert not [message for message in sent if message.get("status", 0) >= 500]


async def test_check_warns_when_a_phone_has_to_serve_two_accounts(client, monkeypatch):
    phone = Platform(**{**DRIVERS["web"].platform.__dict__, "method": "phone"})
    monkeypatch.setitem(DRIVERS, "web", Driver(phone, DRIVERS["web"].publish))
    first = await add_account(client, platform="web")
    ask = {"text": "Hi", "targets": [{"account_id": first, "post_type": "post"}]}
    assert (await ok(client.post("/api/check", json=ask)))[0]["notes"] == []
    second = await add_account(client, platform="web")
    assert "signed in to the app" in (await ok(client.post("/api/check", json=ask)))[0]["notes"][0]
    await ok(client.patch(f"/api/accounts/{second}", json={"options": {"phone": "192.168.1.21:5555"}}))
    assert (await ok(client.post("/api/check", json=ask)))[0]["notes"] == []


@pytest.mark.parametrize(("limit", "errors"), [("", 1), ("0", 1), ("many", 1), ("119", 1), ("120", 0)])
async def test_check_uses_the_limit_of_the_account(client, limit, errors):
    account = await add_account(client)
    await ok(client.patch(f"/api/accounts/{account}", json={"options": {"max_text": limit}}))
    assert len((await ok(client.post("/api/check", json={"text": "x" * 120, "targets": [{"account_id": account, "post_type": "post"}]})))[0]["errors"]) == errors


async def test_edit(client, fake):
    account, other = await add_account(client), await add_account(client, "Other")
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at=at(days=1))))
    edited = await ok(client.put(f"/api/posts/{post['id']}", json=body(other, action="schedule", scheduled_at=at(days=2), text="Better")))
    assert edited["id"] == post["id"] and edited["text"] == "Better" and [target["account_id"] for target in edited["targets"]] == [other]
    back = await ok(client.put(f"/api/posts/{post['id']}", json=body(other, action="draft")))
    assert back["state"] == "draft"
    await finished(client, await ok(client.put(f"/api/posts/{post['id']}", json=body(other, action="now"))))
    await refused(client.put(f"/api/posts/{post['id']}", json=body(other)), 409, "duplicate it")
    await refused(client.put("/api/posts/99", json=body(other)), 404)


@pytest.mark.parametrize("status", ["running", "done", "uncertain", "waiting"])
async def test_a_post_on_its_way_is_not_changed(client, status):
    account = await add_account(client)
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at=at(days=1))))
    client.db.run("UPDATE targets SET status=?", status)
    await refused(client.put(f"/api/posts/{post['id']}", json=body(account)), 409)
    await refused(client.post(f"/api/posts/{post['id']}/move", json={"scheduled_at": at(days=2)}), 409)
    if status == "running":
        await refused(client.delete(f"/api/posts/{post['id']}"), 409, "right now")
        for action in ("retry", "cancel", "rehearse", "assist"):
            await refused(client.post(f"/api/targets/{post['targets'][0]['id']}/{action}"), 409)
        await refused(client.post(f"/api/targets/{post['targets'][0]['id']}/confirm", json={"posted": True}), 409)
    else:
        await ok(client.delete(f"/api/posts/{post['id']}"))


async def test_editing_a_missed_repeating_post_does_not_double_the_series(client):
    """The follow-up exists already. A second one would publish everything twice from now on."""
    account = await add_account(client)
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at=at(days=1), repeat="daily")))
    client.db.run("UPDATE posts SET scheduled_at=?", at(days=-3))
    client.db.run("UPDATE targets SET due_at=?", at(days=-3))
    client.publisher.tick()
    assert (await ok(client.get(f"/api/posts/{post['id']}")))["state"] == "missed" and len(await ok(client.get("/api/posts"))) == 2
    await finished(client, await ok(client.put(f"/api/posts/{post['id']}", json=body(account, action="now", repeat="daily"))))
    client.publisher.tick()
    assert len(await ok(client.get("/api/posts"))) == 2


async def test_move(client):
    account = await add_account(client)
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at=at(days=1), timezone="Europe/Berlin", repeat="monthly")))
    move = f"/api/posts/{post['id']}/move"
    await refused(client.post(move, json={"scheduled_at": at(hours=-1)}), 422, "past")
    moved = await ok(client.post(move, json={"scheduled_at": "2030-01-30T23:30:00Z"}))
    assert (moved["scheduled_at"], moved["targets"][0]["due_at"], moved["repeat_day"]) == ("2030-01-30T23:30:00Z", "2030-01-30T23:30:00Z", 31)  # the 31st in Berlin
    client.db.run("UPDATE targets SET status='missed', attempts=4, error='x', due_at=?", at(days=-1))
    target = (await ok(client.post(move, json={"scheduled_at": at(days=3)})))["targets"][0]
    assert (target["status"], target["attempts"], target["error"]) == ("queued", 0, "")
    client.db.run("UPDATE targets SET status='cancelled'")
    assert (await ok(client.post(move, json={"scheduled_at": at(days=4)})))["targets"][0]["status"] == "cancelled"
    draft = await ok(client.post("/api/posts", json=body(account, action="draft")))
    moved = await ok(client.post(f"/api/posts/{draft['id']}/move", json={"scheduled_at": at(days=1)}))
    assert moved["state"] == "draft" and moved["targets"][0]["due_at"] is None


async def test_duplicate(client):
    account = await add_account(client)
    original = body(account, title="T", link="https://a.example", repeat="daily")
    original["targets"][0]["options"] = {"tone": "loud"}
    post = await finished(client, await ok(client.post("/api/posts", json=original)))
    copy = await ok(client.post(f"/api/posts/{post['id']}/duplicate"))
    assert copy["id"] != post["id"] and copy["state"] == "draft"
    assert (copy["title"], copy["link"], copy["repeat"], copy["scheduled_at"]) == ("T", "https://a.example", "", None)
    target = copy["targets"][0]
    assert (target["options"], target["status"], target["url"], target["committed_at"]) == ({"tone": "loud"}, "draft", "", None)


# ---------------------------------------------------------------- single targets


async def test_retry(client, fake):
    async def refuse(_job):
        raise Rejected("not today")

    account, fake.behave = await add_account(client), refuse
    post = await finished(client, await ok(client.post("/api/posts", json=body(account))))
    target = post["targets"][0]
    assert post["state"] == "failed" and target["error"] == "not today"
    fake.behave = fake.succeed
    await ok(client.post(f"/api/targets/{target['id']}/retry"))
    post = await finished(client, post)
    assert post["state"] == "done" and post["targets"][0]["error"] == ""
    await refused(client.post(f"/api/targets/{target['id']}/retry"), 409, "“done”")  # what is online is not posted again by accident
    log = [entry["message"] for entry in await ok(client.get(f"/api/targets/{target['id']}/log"))]
    assert log[:3] == ["Publishing (attempt 1)", "not today", "Started again by hand"]


async def test_cancel(client, fake):
    account = await add_account(client)
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at=at(days=1))))
    target = post["targets"][0]["id"]
    assert (await ok(client.post(f"/api/targets/{target}/cancel")))["status"] == "cancelled"
    client.db.run("UPDATE targets SET due_at=?", at(seconds=-5))
    client.publisher.tick()
    assert not client.publisher._running and (await ok(client.get(f"/api/posts/{post['id']}")))["state"] == "cancelled"
    await refused(client.post(f"/api/targets/{target}/cancel"), 409)


@pytest.mark.parametrize(("status", "allowed"), [
    ("waiting", True), ("uncertain", True), ("failed", True), ("missed", True), ("queued", False), ("draft", False), ("done", False), ("cancelled", False),
])
@pytest.mark.parametrize("posted", [True, False])
async def test_confirm(client, status, allowed, posted):
    account = await add_account(client)
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at=at(days=1))))
    target = f"/api/targets/{post['targets'][0]['id']}/confirm"
    client.db.run("UPDATE targets SET status=?, committed_at=?", status, "2026-01-01T00:00:00Z" if status == "uncertain" else None)
    await refused(client.post(target, json={"posted": True, "url": "javascript:alert(1)"}), 422)
    if not allowed:
        await refused(client.post(target, json={"posted": posted}), 409)
        return
    row = await ok(client.post(target, json={"posted": posted, "url": "https://fake.example/7" if posted else ""}))
    assert (row["status"], row["url"], bool(row["committed_at"])) == (("done", "https://fake.example/7", True) if posted else ("failed", "", False))
    if status == "uncertain" and posted:
        assert row["committed_at"] == "2026-01-01T00:00:00Z"  # the daily limit counts from the real time


async def test_rehearse_and_assist(client, fake):
    account = await add_account(client)
    draft = await ok(client.post("/api/posts", json=body(account, action="draft")))
    target = draft["targets"][0]["id"]
    await refused(client.post(f"/api/targets/{target}/assist"), 409)
    await ok(client.post(f"/api/targets/{target}/rehearse"))
    await until(lambda: "Rehearsal passed" in str(client.db.all("SELECT message FROM log")))
    assert (await ok(client.get(f"/api/posts/{draft['id']}")))["state"] == "draft" and fake.calls[0].mode == "rehearse"
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at=at(days=1))))
    target, go_on = post["targets"][0]["id"], asyncio.Event()

    async def slow(job):
        await go_on.wait()
        return await fake.succeed(job)

    fake.behave = slow
    await ok(client.post(f"/api/targets/{target}/assist"))
    for mode in ("assist", "rehearse"):  # a second click
        await refused(client.post(f"/api/targets/{target}/{mode}"), 409)
    go_on.set()
    await until(lambda: client.db.one("SELECT status FROM targets WHERE id=?", target)["status"] == "waiting")
    assert (await ok(client.get(f"/api/posts/{post['id']}")))["state"] == "waiting"


async def test_a_platform_that_was_removed(client, monkeypatch):
    account = await add_account(client, platform="web")
    draft = await ok(client.post("/api/posts", json=body(account, action="draft")))
    monkeypatch.delitem(DRIVERS, "web")
    await refused(client.post(f"/api/targets/{draft['targets'][0]['id']}/rehearse"), 409, "not supported")
    await refused(client.post(f"/api/accounts/{account}/check"), 409, "not supported")
    for path in ("/api/accounts", "/api/posts", "/api/platforms"):
        await ok(client.get(path))
    await ok(client.delete(f"/api/accounts/{account}"))


# ---------------------------------------------------------------- live events


def bus(client):
    return client.publisher.bus


async def test_events(client):
    async with listening(client.app) as port, httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as browser:
        assert (await browser.get("/api/events")).status_code == 401
        browser.cookies.set(COOKIE, client.cookies[COOKIE])
        for _ in range(3):
            async with asyncio.timeout(5), browser.stream("GET", "/api/events") as stream:
                assert stream.headers["content-type"].startswith("text/event-stream") and "no-store" in stream.headers["cache-control"]
                lines = stream.aiter_lines()
                assert await anext(lines) == "retry: 3000"
                await ok(client.put("/api/settings", json={"pause": False}))  # runs in a worker thread
                await anext(lines)
                assert json.loads((await anext(lines)).removeprefix("data: ")) == {"kind": "settings"}
                await add_account(client)
                await anext(lines)
                assert json.loads((await anext(lines)).removeprefix("data: "))["kind"] == "accounts"
            await until(lambda: not bus(client)._listeners, 2)  # gone with the client, not only with the next sign of life


async def test_events_end_with_the_session(client):
    async with listening(client.app) as port, httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False, cookies=client.cookies) as browser:
        async with asyncio.timeout(5), browser.stream("GET", "/api/events") as stream:
            await until(lambda: bus(client)._listeners)
            client.db.run("DELETE FROM sessions")
            bus(client).send("posts")
            assert "still here" not in "".join([text async for text in stream.aiter_text()])


async def test_a_client_that_falls_behind_has_to_reconnect(client):
    queue = bus(client).subscribe()
    for number in range(300):
        bus(client).send("log", target=number)
    await asyncio.sleep(0)
    assert queue.get_nowait() is None and queue.empty() and not bus(client)._listeners
    async with listening(client.app) as port, httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False, cookies=client.cookies) as browser:
        async with asyncio.timeout(5), browser.stream("GET", "/api/events") as stream:
            await until(lambda: bus(client)._listeners)
            for number in range(300):
                bus(client).send("log", target=number)
            assert [text async for text in stream.aiter_text()][-1]  # the stream ends, so the browser connects again and reloads


# ---------------------------------------------------------------- the live window


@pytest.fixture
async def window(client, tmp_path_factory):
    """An account with an open window: a fake VNC server that sends everything back."""
    account = await add_account(client, platform="web")
    path = tmp_path_factory.mktemp("s") / "vnc"

    async def echo(reader, writer):
        while data := await reader.read(1000):
            writer.write(data)
        writer.close()

    server = await asyncio.start_unix_server(echo, path)
    client.app.state.browsers.sessions[account] = SimpleNamespace(alive=True, vnc=path, processes=[], touched=0.0)
    async with listening(client.app) as port:
        yield SimpleNamespace(account=account, port=port, url=f"ws://127.0.0.1:{port}/api/accounts/{account}/screen", server=server)
    server.close()
    client.app.state.browsers.sessions.clear()


def connect(window, cookie: str | None, origin: str | None, url: str = ""):
    headers = {"Cookie": f"{COOKIE}={cookie}"} if cookie else {}
    return websockets.connect(url or window.url, origin=origin, additional_headers=headers, subprotocols=["binary"], proxy=None)


async def test_window(client, window):
    viewers = client.app.state.browsers.viewers
    async with connect(window, client.cookies[COOKIE], f"http://127.0.0.1:{window.port}") as socket:
        assert socket.subprotocol == "binary"
        await socket.send(b"hello")
        assert await asyncio.wait_for(socket.recv(), 5) == b"hello" and viewers[window.account] == 1
    await until(lambda: viewers[window.account] == 0)


@pytest.mark.parametrize("origin", ["https://evil.example", "http://127.0.0.1:1", "http://localhost", "null", None])
async def test_window_refuses_other_websites(client, window, origin):
    with pytest.raises(websockets.InvalidStatus) as error:
        async with connect(window, client.cookies[COOKIE], origin):
            pass
    assert error.value.response.status_code == 403 and not client.app.state.browsers.viewers.get(window.account)


@pytest.mark.parametrize("cookie", [None, "guess"])
async def test_window_needs_a_session(window, cookie):
    with pytest.raises(websockets.InvalidStatus):
        async with connect(window, cookie, f"http://127.0.0.1:{window.port}"):
            pass


async def test_window_closes_after_sign_out(client, window, monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr("castwerk.desktop.asyncio.sleep", lambda seconds: real(min(seconds, 0.02)))
    async with connect(window, client.cookies[COOKIE], f"http://127.0.0.1:{window.port}") as socket:
        await ok(client.post("/api/logout"))
        with pytest.raises(websockets.ConnectionClosed):
            await asyncio.wait_for(socket.recv(), 5)


async def test_window_of_an_account_that_has_none(client, window):
    other = window.url.replace(f"/{window.account}/", "/99/")
    window.server.close()  # the screen has crashed
    for url in (other, window.url):
        with pytest.raises(websockets.InvalidStatus):
            async with connect(window, client.cookies[COOKIE], f"http://127.0.0.1:{window.port}", url):
                pass


# ---------------------------------------------------------------- start and stop


async def test_two_servers_never_share_a_data_directory(config, fake):
    async with running(config):
        with pytest.raises(RuntimeError, match="already running"):
            async with running(config):
                pass
    async with running(config):
        pass


async def test_stop_while_publishing(config, fake):
    config.password, started = PASSWORD, asyncio.Event()

    async def hang(job):
        job.commit()
        started.set()
        await asyncio.sleep(60)

    fake.behave = hang
    async with running(config) as client:
        await ok(client.post("/api/login", json={"password": PASSWORD}))
        post = await ok(client.post("/api/posts", json=body(await add_account(client))))
        await started.wait()
    async with running(config) as client:
        await ok(client.post("/api/login", json={"password": PASSWORD}))
        assert (await ok(client.get(f"/api/posts/{post['id']}")))["state"] == "uncertain"
        await asyncio.sleep(0.05)
    assert len(fake.calls) == 1


async def test_health(guest):
    assert await ok(guest.get("/api/health")) == {"ok": True}


# ---------------------------------------------------------------- found in the review


@pytest.mark.parametrize(("host", "status"), [
    ("localhost:8420", 200), ("127.0.0.1:8420", 200), ("[::1]:8420", 200), ("192.168.1.5", 200), ("nas:8420", 200), ("castwerk.local", 200),
    ("evil.example:8420", 403), ("127.0.0.1.evil.example", 403), ("localhost.evil.example", 403), ("", 403),
])
async def test_a_website_cannot_choose_the_first_password(guest, host, status):
    """A website may let its own name point to 127.0.0.1, and would then look like Castwerk to the browser."""
    reply = await guest.post("/api/setup", json={"password": PASSWORD}, headers={"Host": host})
    assert reply.status_code == status and (guest.db.setting("password") is not None) == (status == 200)


@pytest.mark.parametrize(("sent", "kept"), [("America/New_York", "America/New_York"), ("Nowhere/City", "Europe/Berlin"), ("", "Europe/Berlin")])
async def test_the_first_visitor_brings_the_time_zone(guest, sent, kept):
    await ok(guest.post("/api/setup", json={"password": PASSWORD, "timezone": sent}))
    assert (await ok(guest.get("/api/state")))["timezone"] == kept
    await ok(guest.put("/api/settings", json={"timezone": "Asia/Tokyo"}))
    await ok(guest.post("/api/login", json={"password": PASSWORD, "timezone": "America/New_York"}))
    assert (await ok(guest.get("/api/state")))["timezone"] == "Asia/Tokyo"  # what somebody chose stays


async def test_a_stranger_behind_the_proxy_does_not_lock_the_owner_out(config, fake):
    config.secure_cookie = True
    async with running(config) as client:
        client.db.set_setting("password", app_module.hash_password(PASSWORD))

        async def login(password, *addresses):
            return (await client.post("/api/login", json={"password": password}, headers={"X-Forwarded-For": ", ".join(addresses)})).status_code

        assert [await login("wrong", f"10.0.0.{n}", "203.0.113.9") for n in range(9)][-1] == 429  # only the last address is from the proxy
        assert await login(PASSWORD, "198.51.100.1") == 200


async def test_a_proxy_that_adds_a_line_of_its_own(config, fake):
    """HAProxy leaves the line of the visitor alone and adds a second one."""
    config.secure_cookie = True
    async with running(config) as client:
        client.db.set_setting("password", app_module.hash_password(PASSWORD))
        for number in range(9):
            headers = [("X-Castwerk", "1"), ("X-Forwarded-For", f"10.9.8.{number}"), ("X-Forwarded-For", "203.0.113.9")]
            last = (await client.post("/api/login", json={"password": "wrong"}, headers=headers)).status_code
        assert last == 429


async def test_cancelling_one_post_leaves_the_filled_in_page_of_another(client, fake, monkeypatch):
    closed = []

    async def stop(account_id):
        closed.append(account_id)

    monkeypatch.setattr(client.app.state.browsers, "stop", stop)
    account = await add_account(client)
    first, second = [(await ok(client.post("/api/posts", json=body(account, action="draft"))))["targets"][0]["id"] for _ in range(2)]
    client.db.update("targets", first, status="waiting")
    client.db.update("targets", second, status="waiting", shot="filled-in.jpg")
    await ok(client.post(f"/api/targets/{first}/cancel"))
    assert not closed
    await ok(client.post(f"/api/targets/{second}/cancel"))
    assert closed == [account]


async def test_the_header_means_nothing_without_a_proxy(client):
    codes = [(await client.post("/api/login", json={"password": "wrong"}, headers={"X-Forwarded-For": f"10.0.0.{n}"})).status_code for n in range(9)]
    assert codes[-1] == 429


async def test_a_new_password_from_outside_ends_all_keys(config, fake):
    async with running(config) as client:
        client.db.set_setting("password", app_module.hash_password(PASSWORD))
        client.db.insert("api_keys", name="stranger", token_hash="x", ending="x", created_at="now")
    config.password = PASSWORD
    async with running(config) as client:
        assert client.db.all("SELECT * FROM api_keys")
    config.password = "another long password"
    async with running(config) as client:
        assert not client.db.all("SELECT * FROM api_keys")


@pytest.mark.parametrize("path", ["/api/login", "/api/posts"])
async def test_only_uploads_may_be_large(client, path):
    read = 0

    async def endless():
        nonlocal read
        while read < 200:
            read += 1
            yield b"0" * 1_000_000

    await refused(client.post(path, content=endless()), 413)
    assert read < 15


async def test_health_notices_a_dead_scheduler(guest, monkeypatch):
    guest.publisher.beat -= 200
    await refused(guest.get("/api/health"), 503, "scheduler")


async def test_what_a_crash_left_behind_is_removed(config, fake):
    for path in (config.media_dir / "part-1.mp4", config.cache_dir / "a.part.mp4", config.media_dir / "keep.mp4", config.cache_dir / "b.mp4"):
        path.write_bytes(b"x")
    async with running(config):
        assert [file.name for file in (*config.media_dir.iterdir(), *config.cache_dir.iterdir())] == ["keep.mp4", "b.mp4"]


@pytest.mark.parametrize("name", ["photo.heic", "photo.avif", "turned.png", "turned.webp", "really-a-png.jpg"])
async def test_photos_become_upright_and_readable(client, samples, tmp_path, config, name):
    pillow_heif = pytest.importorskip("pillow_heif")
    from PIL import Image

    pillow_heif.register_heif_opener()
    exif = Image.Exif()
    if "photo" not in name:
        exif[0x0112] = 6
    source = tmp_path / name
    with Image.open(samples / "wide.jpg") as image:
        image.save(source, {"jpg": "PNG"}.get(name[-3:]), exif=exif)
    shown = await ok(client.post(f"/api/media?name={name}", content=source.read_bytes()))
    assert (shown["width"], shown["height"]) == ((1280, 720) if "photo" in name else (720, 1280)) and shown["kind"] == "image"
    [file] = config.media_dir.iterdir()
    assert file.stat().st_size == shown["size"] and file.suffix == (".jpg" if "photo" in name else ".png" if "png" in name else ".webp")
    assert (await client.get(f"/api/media/{shown['id']}/thumb")).status_code == 200


async def test_the_file_of_a_series_stays_when_one_post_is_skipped(client, fake, samples):
    account = await add_account(client)
    media = (await ok(client.post("/api/media?name=wide.jpg", content=(samples / "wide.jpg").read_bytes())))["id"]
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at=at(days=1), media=[media], repeat="weekly")))
    await ok(client.post(f"/api/targets/{post['targets'][0]['id']}/cancel"))
    await refused(client.delete(f"/api/media/{media}"), 409, "still uses")
    await ok(client.delete(f"/api/posts/{post['id']}"))
    await ok(client.delete(f"/api/media/{media}"))
    assert (await ok(client.post("/api/media?name=wide.jpg", content=(samples / "wide.jpg").read_bytes())))["id"] > media


async def test_files_by_number(client, samples):
    for name in ("wide.jpg", "tall.jpg"):
        await ok(client.post(f"/api/media?name={name}", content=(samples / name).read_bytes()))
    assert [item["name"] for item in await ok(client.get("/api/media?ids=1,99,x,"))] == ["wide.jpg"]
    assert await ok(client.get("/api/media?ids=x")) == []


async def test_a_corrected_text_leaves_the_rhythm_of_a_series_alone(client):
    account = await add_account(client)
    planned = body(account, action="schedule", scheduled_at="2028-01-31T02:30", timezone="Europe/Berlin", repeat="monthly")
    post = await ok(client.post("/api/posts", json=planned))
    assert (post["repeat_day"], post["repeat_time"]) == (31, "02:30")
    client.db.update("posts", post["id"], scheduled_at="2028-02-29T01:30:00Z")  # a follow-up in a short month
    same = await ok(client.put(f"/api/posts/{post['id']}", json={**planned, "scheduled_at": "2028-02-29T02:30", "text": "Corrected"}))
    assert (same["repeat_day"], same["text"]) == (31, "Corrected")
    later = await ok(client.post(f"/api/posts/{post['id']}/move", json={"scheduled_at": "2028-02-29T09:15"}))
    assert (later["repeat_day"], later["repeat_time"]) == (31, "09:15")
    moved = await ok(client.put(f"/api/posts/{post['id']}", json={**planned, "scheduled_at": "2028-02-20T04:00"}))
    assert (moved["repeat_day"], moved["repeat_time"]) == (20, "04:00")


async def test_a_draft_keeps_its_repeat(client):
    draft = await ok(client.post("/api/posts", json={**body(await add_account(client)), "action": "draft", "repeat": "weekly"}))
    assert (draft["state"], draft["repeat"], draft["scheduled_at"]) == ("draft", "weekly", None)


async def test_posts_by_status_and_time(client, fake):
    account = await add_account(client)
    made = {}
    for state in ("scheduled", "uncertain", "waiting", "failed", "missed", "done", "cancelled"):
        post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at="2030-07-01T18:00")))
        client.db.run("UPDATE targets SET status=? WHERE post_id=?", "queued" if state == "scheduled" else state, post["id"])
        made[state] = post["id"]
    made["draft"] = (await ok(client.post("/api/posts", json=body(account, action="draft"))))["id"]
    for state, post_id in made.items():
        assert [post["id"] for post in await ok(client.get(f"/api/posts?status={state}"))] == [post_id], state
    assert [post["id"] for post in await ok(client.get("/api/posts?status=queued"))] == [made["scheduled"]]
    await refused(client.get("/api/posts?status=failled"), 422, "use one of")
    assert len(await ok(client.get("/api/posts?start=2030-07-01T18:00&end=2030-07-01T18:01"))) == 7  # local time, like scheduled_at
    assert len(await ok(client.get("/api/posts?start=2030-07-01&end=2030-07-02&limit=3"))) == 3
    assert not await ok(client.get("/api/posts?start=2030-07-01T18:01"))


async def test_posts_planned_far_ahead_hide_nothing(client, fake, monkeypatch):
    """The newest 500 posts are listed. Whoever plans 500 ahead must still see what waits for a click today."""
    account = await add_account(client)
    waiting = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at="2030-01-01T18:00")))
    client.db.run("UPDATE targets SET status='waiting' WHERE post_id=?", waiting["id"])
    draft = await ok(client.post("/api/posts", json=body(account, action="draft")))
    many = (await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at="2031-01-01T18:00"))))["id"]
    columns = "brand_id, title, text, link, media, timezone, repeat, status, scheduled_at, created_at, updated_at"
    numbers = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<600)"
    client.db.run(f"{numbers} INSERT INTO posts ({columns}) SELECT {columns} FROM posts, n WHERE id=?", many)
    client.db.run("INSERT INTO targets (post_id, account_id, post_type, status) SELECT id, ?, 'post', 'queued' FROM posts WHERE id>?", account, many)
    listed = await ok(client.get("/api/posts"))
    assert len(listed) == 603 and {waiting["id"], draft["id"]} <= {post["id"] for post in listed}
    client.db.run("UPDATE targets SET status='done' WHERE status='queued'")
    listed = await ok(client.get("/api/posts"))
    assert len(listed) == 502 and {waiting["id"], draft["id"]} <= {post["id"] for post in listed}
    assert len(await ok(client.get("/api/posts?limit=3"))) == 3


async def test_an_older_version_never_replaces_a_newer_one(client, fake):
    """The post is open on the computer while somebody changes it on the phone."""
    account = await add_account(client)
    post = await ok(client.post("/api/posts", json=body(account, action="draft")))
    client.db.run("UPDATE posts SET updated_at='2026-01-01T10:00:00Z' WHERE id=?", post["id"])
    await ok(client.put(f"/api/posts/{post['id']}", json={**body(account, text="From the phone"), "action": "draft", "base": "2026-01-01T10:00:00Z"}))
    await refused(client.put(f"/api/posts/{post['id']}", json={**body(account), "action": "draft", "base": "2026-01-01T10:00:00Z"}), 409, "changed somewhere else")
    assert (await ok(client.get(f"/api/posts/{post['id']}")))["text"] == "From the phone"
    await ok(client.put(f"/api/posts/{post['id']}", json={**body(account, text="From a script"), "action": "draft"}))  # scripts do not have to name one


async def test_two_changes_in_the_same_second_are_two_versions(client, fake):
    account = await add_account(client)
    seen = [await ok(client.post("/api/posts", json=body(account, action="draft")))]
    for number in range(3):
        seen.append(await ok(client.put(f"/api/posts/{seen[0]['id']}", json={**body(account, text=f"{number}"), "action": "draft", "base": seen[-1]["updated_at"]})))
    assert len({post["updated_at"] for post in seen}) == 4
    for post in seen[:3]:
        await refused(client.put(f"/api/posts/{post['id']}", json={**body(account), "action": "draft", "base": post["updated_at"]}), 409, "changed somewhere else")


async def test_lines_of_windows(client):
    account = await add_account(client)
    target = {"account_id": account, "post_type": "post", "options": {"text": "One\r\ntwo", "alt": {"1": "a\rb"}}}
    post = await ok(client.post("/api/posts", json={**body(account, text="One\r\n\r\ntwo", action="draft"), "targets": [target]}))
    assert post["text"] == "One\n\ntwo" and post["targets"][0]["options"] == {"text": "One\ntwo", "alt": {"1": "a\nb"}}


async def test_a_wrong_address_gets_a_sentence(client, fake):
    account = await add_account(client)
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at="2030-07-01T18:00")))
    client.db.run("UPDATE targets SET status='failed' WHERE post_id=?", post["id"])
    await refused(client.post(f"/api/targets/{post['targets'][0]['id']}/confirm", json={"posted": True, "url": "not an address"}), 422, "has to start with https://")
    await refused(client.put("/api/settings", json={"notify_url": "phone"}), 422, "has to start with https://")


@pytest.mark.parametrize("link", ["twitch.tv/me", "javascript:alert(1)", "https://"])
async def test_a_link_needs_an_address(client, link):
    account = await add_account(client)
    await refused(client.post("/api/posts", json=body(account, link=link)), 422, "link: the link has to start with https://")
    override = {**body(account), "targets": [{"account_id": account, "post_type": "post", "options": {"link": link}}]}
    await refused(client.post("/api/posts", json=override), 422, "the link has to start with https://")


async def test_a_platform_that_does_not_answer_is_no_sign_out(client, fake):
    account = await add_account(client)

    async def silent(_secrets, _options):
        raise DriverError("Fake cannot be reached")

    fake.check = silent
    shown = await ok(client.post(f"/api/accounts/{account}/check"))
    assert (shown["status"], shown["status_note"]) == ("connected", "Fake cannot be reached")


async def test_a_pdf_in_the_library(client):
    item = await upload(client, "Slides.PDF", PLAIN)
    assert (item["kind"], item["pages"], item["mime"], item["name"]) == ("document", 2, "application/pdf", "Slides.PDF")
    thumb = await client.get(f"/api/media/{item['id']}/thumb")
    assert thumb.status_code == 200 and thumb.content.startswith(b"\xff\xd8")
    assert "password" in (await upload(client, "locked.pdf", LOCKED, 422))["detail"]
    photo = await upload(client, "photo.pdf", b"\xff\xd8 not a PDF", 422)
    assert "damaged" in photo["detail"]


async def test_answers_in_the_language_of_the_browser(client):
    german = {"X-Castwerk-Language": "de"}
    client.cookies.clear()
    assert (await client.get("/api/posts", headers=german)).json()["detail"] == "bitte anmelden"
    assert (await client.get("/api/posts", headers={"X-Castwerk-Language": "xx"})).json()["detail"] == "please sign in"


async def test_the_first_brand_has_a_german_name(guest):
    await ok(guest.post("/api/setup", json={"password": PASSWORD}, headers={"X-Castwerk-Language": "de"}))
    assert [brand["name"] for brand in await ok(guest.get("/api/brands"))] == ["Meine Marke"]


async def test_a_post_for_the_next_stream(client):
    account = await add_account(client)
    post = await ok(client.post("/api/posts", json=body(account, action="live", text="Live: {title}", on_live="always")))
    assert (post["state"], post["on_live"], post["scheduled_at"], post["targets"][0]["status"]) == ("live", "always", None, "draft")
    await refused(client.post(f"/api/posts/{post['id']}/move", json={"scheduled_at": at(hours=1)}), 409, "waits for your stream")
    assert [item["id"] for item in await ok(client.get("/api/posts?status=live"))] == [post["id"]]
    script = await ok(client.post("/api/live/script", json={"address": "http://localhost:8420"}))
    key = re.search(r'"(cwk_[^"]+)"', script["content"])[1]
    await refused(client.post("/api/live/script", json={"address": 'http://x" & calc'}), 422)
    async with httpx.AsyncClient(transport=client._transport, base_url="http://localhost", headers={"Authorization": f"Bearer {key}"}) as obs:
        await refused(obs.get("/api/posts"), 403, "API key")
        assert await ok(obs.post("/api/live", json={"state": "started", "title": "FREE COINS", "link": "https://evil.example"})) == {"new": True}
        assert await ok(obs.post("/api/live", json={"state": "started"})) == {"new": False}
    assert (await ok(client.get("/api/live")))["waiting"] and (await ok(client.post("/api/live/now", json={"posts": [post["id"], 99]}))) == {"posts": 1}
    texts = [item["text"] for item in await ok(client.get("/api/posts"))]
    assert sorted(texts) == ["Live:", "Live: {title}"]
    changed = await ok(client.put(f"/api/posts/{post['id']}", json=body(account, action="draft", text="No more {title}", on_live="once")))
    assert changed["state"] == "draft" and changed["on_live"] == "once"  # a draft remembers what it was meant for
    assert (await ok(client.post(f"/api/posts/{post['id']}/duplicate")))["on_live"] == "once"
    wrong = body(account, action="now", text="Now: {title}")
    [found] = await ok(client.post("/api/check", json={"text": "Now: {title}", "targets": wrong["targets"], "action": "now"}))
    assert not found["errors"] and "{title} is only filled in when a post waits for your stream" in found["notes"]  # it may be meant like that
    text = "x" * 85 + "{title}"  # 92 as it is written, 109 with a title like the one in the example
    for action, errors in (("draft", 0), ("live", 1)):
        [found] = await ok(client.post("/api/check", json={"text": text, "targets": wrong["targets"], "action": action}))
        assert len(found["errors"]) == errors


async def test_a_script_of_the_user_knows_the_title(client):
    account = await add_account(client)
    await ok(client.post("/api/posts", json=body(account, action="live", text="Live: {title}", on_live="once")))
    await ok(client.put("/api/live", json={"delay": 0, "confirm": False}))
    assert await ok(client.post("/api/live", json={"title": "From my own script"})) == {"new": True}
    await until(lambda: client.db.one("SELECT text FROM posts")["text"] == "Live: From my own script")


async def test_a_check_and_the_people(client, fake, window):
    """The window of an account that is being checked shows the sample, and nobody may press a button there."""
    post = await ok(client.post("/api/posts", json=body(window.account, action="schedule", scheduled_at=at(hours=1))))
    target, seen = post["targets"][0]["id"], []

    async def hold(job):
        seen.append(job.text)
        if len(seen) == 1:
            await asyncio.Event().wait()
        job.commit()

    fake.behave = hold
    client.db.run("UPDATE accounts SET status='connected'")
    client.app.state.browsers.sessions.clear()
    await ok(client.post("/api/checkup", json={"account_id": window.account, "post_type": "post"}))
    await until(lambda: seen)
    client.app.state.browsers.sessions[window.account] = SimpleNamespace(alive=True, vnc="", processes=[], touched=0.0)
    [account] = await ok(client.get("/api/accounts"))
    assert (account["checking"], account["window"], account["busy"]) == (True, False, True)
    with pytest.raises(websockets.InvalidStatus):
        await connect(window, client.cookies[COOKIE], f"http://127.0.0.1:{window.port}")
    client.app.state.browsers.sessions.clear()
    fill, other = await asyncio.gather(client.post(f"/api/targets/{target}/rehearse"), client.post(f"/api/targets/{target}/cancel"))
    assert (fill.status_code, other.status_code) == (200, 200)
    await until(lambda: len(seen) > 1)
    assert seen[1] == "Hello"
    await ok(client.put("/api/settings", json={"checkup": "weekly", "checkup_day": 1}))
    assert client.db.setting("checkup_plan")["plan"][0] == 1


async def test_a_post_that_is_deleted_while_a_check_makes_way(client, monkeypatch):
    account = await add_account(client)
    post = await ok(client.post("/api/posts", json=body(account, action="schedule", scheduled_at=at(hours=1))))

    @asynccontextmanager
    async def for_the_user(_account):
        await ok(client.delete(f"/api/posts/{post['id']}"))
        yield

    monkeypatch.setattr(client.publisher, "for_the_user", for_the_user)
    await refused(client.post(f"/api/targets/{post['targets'][0]['id']}/assist"), 404, "")


async def test_a_window_that_was_just_opened_is_not_taken_away(client, monkeypatch):
    """The page needs a moment until it is connected. A check that starts in this moment would close the window."""
    browsers, starts = client.app.state.browsers, []

    async def start(account_id, urls, debug):
        starts.append(account_id)
        browsers.sessions[account_id] = Session(account_id, 1, Path("vnc"), 0, [])
        return browsers.sessions[account_id]

    monkeypatch.setattr(browsers, "_start", start)
    account = await add_account(client, platform="web")
    await ok(client.post(f"/api/accounts/{account}/window"))
    assert starts == [account] and browsers.in_use(account)
    with pytest.raises(BrowserBusy):
        async with browsers.attached(account):
            pass
    browsers.arrived(account)  # somebody was there and has left again
    assert not browsers.in_use(account)
    browsers.sessions.clear()

