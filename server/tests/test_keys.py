"""API keys: what a script can do, and what it can never do."""

import re

import httpx
import pytest
from fastapi.routing import APIRoute

from castwerk import clock, keys
from castwerk.app import OPEN_PATHS, create_app
from castwerk.config import Config

MAY = {
    ("GET", "/api/platforms"), ("GET", "/api/brands"), ("GET", "/api/accounts"), ("GET", "/api/media"), ("GET", "/api/posts"),
    ("GET", "/api/media/{media_id}/file"), ("GET", "/api/media/{media_id}/thumb"), ("GET", "/api/posts/{post_id}"),
    ("GET", "/api/targets/{target_id}/log"), ("GET", "/api/shots/{name}"), ("POST", "/api/media"), ("POST", "/api/check"), ("POST", "/api/posts"),
    ("POST", "/api/posts/{post_id}/move"), ("POST", "/api/posts/{post_id}/duplicate"), ("POST", "/api/targets/{target_id}/retry"),
    ("POST", "/api/targets/{target_id}/cancel"), ("POST", "/api/targets/{target_id}/confirm"), ("POST", "/api/targets/{target_id}/{mode}"),
    ("PUT", "/api/posts/{post_id}"), ("DELETE", "/api/posts/{post_id}"), ("DELETE", "/api/media/{media_id}"),
}

PLANNED = {"text": "Hi", "targets": [{"account_id": 1, "post_type": "post"}], "action": "schedule", "scheduled_at": "2030-07-01T18:00"}


@pytest.fixture
async def site(tmp_path, monkeypatch):
    monkeypatch.delenv("CASTWERK_PASSWORD", raising=False)
    app = create_app(Config(data_dir=tmp_path / "data", web_dir=tmp_path))
    at = {"transport": httpx.ASGITransport(app), "base_url": "http://castwerk"}
    async with httpx.AsyncClient(**at, headers={"X-Castwerk": "1"}) as owner, httpx.AsyncClient(**at) as script:
        await owner.post("/api/setup", json={"password": "correct horse battery"})
        made = (await owner.post("/api/keys", json={"name": "stream script"})).json()
        script.headers["Authorization"] = f"Bearer {made['key']}"
        app.state.db.insert("accounts", brand_id=1, platform="x", label="Me", created_at=clock.iso(clock.now()))
        yield app, owner, script, made


async def test_the_key_is_shown_once_and_can_be_revoked(site):
    app, owner, script, made = site
    [shown] = (await owner.get("/api/keys")).json()
    assert shown["name"] == "stream script" and shown["used_at"] is None and "token_hash" not in shown
    assert made["key"].endswith(shown["ending"]) and made["key"] not in str(app.state.db.all("SELECT * FROM api_keys"))
    assert (await script.get("/api/accounts")).status_code == 200
    assert (await owner.get("/api/keys")).json()[0]["used_at"]
    await owner.delete(f"/api/keys/{made['id']}")
    assert (await script.get("/api/accounts")).status_code == 401


async def test_only_what_scripts_need(site):
    app, _, script, _ = site
    seen = set()
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/") or route.path in OPEN_PATHS:
            continue
        path = re.sub(r"\{name\}", "0" * 24 + ".jpg", route.path.replace("{mode}", "rehearse"))
        path = re.sub(r"\{\w+\}", "99", path)
        for method in route.methods - {"HEAD"}:
            if keys.allowed(method, path):
                seen.add((method, route.path))
            else:
                assert (await script.request(method, path)).status_code == 403, (method, path)
    assert seen == MAY


@pytest.mark.parametrize("header", ["Bearer nonsense", "Bearer ", "Bearer cwk_" + "a" * 43, "bearer cwk_ä"])
async def test_wrong_keys(site, header):
    _, owner, _, _ = site
    answer = await owner.get("/api/accounts", headers={"Authorization": header.encode()})  # a valid cookie does not help a wrong key
    assert answer.status_code == 401


async def test_a_post_with_a_local_time(site):
    _, owner, script, _ = site
    await owner.put("/api/settings", json={"timezone": "Europe/Berlin"})
    post = (await script.post("/api/posts", json=PLANNED)).json()
    assert post["scheduled_at"] == "2030-07-01T16:00:00Z" and post["brand_id"] == 1 and post["state"] == "scheduled"


async def test_sending_twice_posts_once(site):
    _, _, script, _ = site
    first, again = [(await script.post("/api/posts", json=PLANNED, headers={"Idempotency-Key": "stream-1"})).json() for _ in range(2)]
    other = (await script.post("/api/posts", json=PLANNED, headers={"Idempotency-Key": "stream-2"})).json()
    assert first["id"] == again["id"] != other["id"] and len((await script.get("/api/posts")).json()) == 2
