"""Backup and restore with the real application: make data, back it up, restore it somewhere else, start again, compare."""

import asyncio
import io
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import threading
import tracemalloc
from contextlib import asynccontextmanager, closing
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest
from cryptography.fernet import Fernet
from playwright.async_api import expect
from test_design import WEB, interface, packages  # noqa: F401
from test_design import opened as browser

from castwerk import app as app_module
from castwerk import backup, clock
from castwerk.app import COOKIE, OPEN_PATHS, create_app
from castwerk.config import Config
from castwerk.db import SCHEMA, Database
from castwerk.vault import Vault, hash_password

PASSWORD = "Größe 🎉 zählt nicht"
SECRETS = {"token": "123456:ABCdef-ghiJKLmnoPQRstuVWXyz_0123456789"}
HEADER = {"X-Castwerk": "1"}
TABLES = ("brands", "accounts", "media", "posts", "slots", "snippets")


@pytest.fixture(autouse=True)
def ended(monkeypatch):
    """Counts how often Castwerk wanted to restart. The numbers for scrypt are small here, the real ones take half a second each."""
    ends = []
    monkeypatch.setattr(backup, "end_process", lambda: ends.append(1))
    monkeypatch.setattr(backup, "SCRYPT", (10, 8, 1))
    return ends


@asynccontextmanager
async def opened(config: Config, cookies: dict | None = None, host: str = "castwerk.local"):
    """The application after a start, without its scheduler, so that nothing changes by itself."""
    app = create_app(config)
    transport = httpx.ASGITransport(app, raise_app_exceptions=False, client=("192.168.1.2", 1))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://{host}", headers=HEADER, cookies=cookies) as client:
        client.app, client.db, client.config = app, app.state.db, config
        yield client
    app.state.db.close()


async def ok(reply):
    reply = await asyncio.wait_for(reply, 15)
    assert reply.status_code == 200, reply.text
    return reply.json()


async def refused(reply, status: int, words: str) -> None:
    reply = await asyncio.wait_for(reply, 15)
    assert reply.status_code == status and words in reply.json()["detail"], reply.text


def at(**later) -> str:
    return clock.iso(clock.now() + timedelta(**later))


def fill(client, samples: Path) -> None:
    """An installation somebody has worked with for a while."""
    db, config, now = client.db, client.config, at()
    db.set_setting("password", hash_password(PASSWORD))
    db.set_setting("timezone", "Europe/Berlin")
    client.cookies.set(COOKIE, app_module.Sessions(db).create())
    db.insert("brands", name="Zweite Marke 🎮", created_at=now)
    db.insert("slots", brand_id=2, weekday=4, time="18:00")
    db.insert("snippets", brand_id=2, name="Tags", text="#live")
    for label in ("Main", "Other"):
        db.insert("accounts", brand_id=1, platform="discord", label=label, secrets=client.app.state.vault.seal(SECRETS), status="connected", created_at=now)
    for number, name in enumerate(("wide.jpg", "wide.mp4", "square.png"), start=1):
        file = f"{number:032x}{Path(name).suffix}"
        shutil.copy(samples / name, config.media_dir / file)
        db.insert("media", name=name, file=file, kind="image", mime="image/jpeg", size=(samples / name).stat().st_size, sha256=file, created_at=now)
    db.insert("posts", brand_id=1, text="Hallo", media=[1, 2], status="scheduled", scheduled_at=at(days=1), created_at=now, updated_at=now)
    states = {
        "queued": {"due_at": at(days=1)}, "missed": {"status": "queued", "due_at": at(hours=-1)}, "done": {"due_at": at(hours=-2), "committed_at": at(hours=-2)},
        "uncertain": {"status": "running", "due_at": at(), "committed_at": at()}, "again": {"status": "running", "due_at": at()},
        "draft": {"status": "running", "resume": "draft"}, "rehearsed": {"status": "running", "resume": "queued", "due_at": at(days=1), "committed_at": at()},
    }
    for post_type, values in states.items():
        db.insert("targets", post_id=1, account_id=1, post_type=post_type, shot="0" * 24 + ".jpg", **{"status": post_type, **values})
    db.insert("log", target_id=1, at=now, level="info", message="Planned", shot="1" * 24 + ".jpg")
    (config.data_dir / "selectors.json").write_text('{"x": {"post": "button"}}')
    (config.shots_dir / f"{'0' * 24}.jpg").write_bytes(b"shot")
    profile(config, 1)


def profile(config: Config, account: int) -> None:
    folder = config.profiles_dir / str(account)
    deep = "Default/IndexedDB/https_www.example.com_0.indexeddb.leveldb/" + "x" * 120 + "/ü 1.ldb"
    for name in ("Default/Network/Cookies", "Local State", "instagrapi.json", "Default/Empty", deep):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"" if name.endswith("Empty") else f"signed in as {account}: {name}".encode())
    for name in ("Default/Cache/Cache_Data/f_1", "Default/Code Cache/js/1", "Default/Service Worker/CacheStorage/1/2", "Default/GPUCache/data_0", "Crashpad/1.dmp"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"rubbish")
    (folder / "SingletonLock").symlink_to("otherhost-1")


@pytest.fixture
async def source(config, samples):
    async with opened(config) as client:
        fill(client, samples)
        yield client


@pytest.fixture
def empty(tmp_path) -> Config:
    return Config(data_dir=tmp_path / "second", web_dir=tmp_path / "web")


async def made(client, **more) -> bytes:
    ready = await ok(client.post("/api/backup", json={"password": PASSWORD, **more}))
    reply = await client.get(ready["address"])
    assert reply.status_code == 200 and len(reply.content) == ready["size"] == int(reply.headers["content-length"])
    assert reply.headers["content-disposition"] == f'attachment; filename="{ready["name"]}"' and "no-store" in reply.headers["cache-control"]
    await settled(lambda: not any(client.config.data_dir.glob("backup-*")))  # the copies are deleted in the background
    return reply.content


def sent(client, content, password: str = PASSWORD, **more):
    return client.post("/api/restore", content=content, headers={"X-Backup-Password": quote(password)}, **more)


def decided(client, token: str):
    return client.post("/api/restore/now", json={"token": token})


async def restored(client, content) -> dict:
    """Both steps. The next start has the new state."""
    return await ok(decided(client, (await ok(sent(client, content)))["token"]))


def signed_in(client) -> None:
    """As a browser of its own, each time."""
    if client.db.setting("password") is None:
        client.db.set_setting("password", hash_password(PASSWORD))
    client.cookies.set(COOKIE, app_module.Sessions(client.db).create())


def rows(db: Database) -> dict:
    return {table: db.all(f"SELECT * FROM {table} ORDER BY id") for table in TABLES}


def files(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file() and not path.is_symlink()}


def leftovers(config: Config) -> list[str]:
    return sorted(path.name for path in config.data_dir.iterdir() if path.name.startswith(("backup-", "restore-", "before-")))


async def settled(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


# ---------------------------------------------------------------- the whole way


async def test_round_trip(source, empty, ended):
    before, media = rows(source.db), files(source.config.media_dir)
    key = (await ok(source.post("/api/keys", json={"name": "script"})))["key"]
    source.db.insert("checks", account_id=1, post_type="message", status="ok", shot="2" * 24 + ".jpg")
    content = await made(source)
    for word in (b"signed in as", b"discord", SECRETS["token"].encode(), b"SQLite", b"manifest", "Größe".encode()):
        assert word not in content
    assert leftovers(source.config) == []

    async with opened(empty) as client:
        about = await ok(sent(client, content[: 3 * backup.PIECE], params={"check": True}))
        assert (about["accounts"], about["posts"], about["media"]) == (2, 1, True) and about["size"] > 1000
        assert not leftovers(empty)
        await restored(client, content)
        assert ended == [1] and client.db.all("SELECT * FROM accounts") == []  # nothing has changed until the restart
    async with opened(empty, dict(source.cookies)) as client:
        after = rows(client.db)
        assert {table: after[table] for table in TABLES} == before
        assert files(empty.media_dir) == media and leftovers(empty) == []  # an empty installation is not worth keeping
        kept = files(source.config.profiles_dir / "1")
        assert files(empty.profiles_dir / "1") == {name: data for name, data in kept.items() if data != b"rubbish"} and len(kept) == 10
        assert not (empty.profiles_dir / "1" / "SingletonLock").is_symlink()
        assert Vault(empty.data_dir).open(after["accounts"][1]["secrets"]) == SECRETS
        assert (empty.data_dir / "selectors.json").read_text() == '{"x": {"post": "button"}}'
        assert client.db.setting("installation") not in (source.db.setting("installation"), None)  # so no browser mixes the two up
        # Neither the old sign-in nor the key for scripts works here, but the password does.
        assert (await ok(client.get("/api/state"))) | {"language": ""} == {"setup": False, "signed_in": False, "language": ""}
        assert (await client.get("/api/posts", headers={"Authorization": f"Bearer {key}"})).status_code == 401
        client.cookies.clear()
        await ok(client.post("/api/login", json={"password": PASSWORD}))
        assert not client.db.all("SELECT 1 FROM targets WHERE shot<>'' UNION SELECT 1 FROM log WHERE shot<>'' UNION SELECT 1 FROM checks WHERE shot<>''")


async def test_nothing_goes_out_by_itself(source, empty):
    content = await made(source)
    async with opened(empty) as client:
        await restored(client, content)
    async with opened(empty) as client:
        found = {row["post_type"]: row for row in client.db.all("SELECT * FROM targets")}
        assert {name: row["status"] for name, row in found.items()} == {
            "queued": "queued", "missed": "missed", "done": "done", "uncertain": "uncertain", "again": "missed", "draft": "draft", "rehearsed": "queued"}
        assert "sent" in found["uncertain"]["error"] and "account" in found["missed"]["hint"] and found["missed"]["finished_at"]
        assert not any(row["resume"] for row in found.values())
        assert client.db.setting("pause") is True and client.db.setting("restored")["missed"] == 3
        assert client.db.one("SELECT COUNT(*) AS n FROM log WHERE level='warning'")["n"] == 3
        assert client.db.setting("live_memory")["restored"] > at(minutes=-1)  # the rest of it is in test_live.py
        signed_in(client)
        await ok(client.put("/api/settings", json={"grace_minutes": 5}))
        assert (await ok(client.get("/api/backup")))["restored"]["missed"] == 3
        for pause in (False, True):  # the note belongs to the first pause, not to a holiday weeks later
            await ok(client.put("/api/settings", json={"pause": pause}))
            assert (await ok(client.get("/api/backup")))["restored"] is None
        await ok(client.put("/api/settings", json={"pause": False}))
    async with opened(empty) as client:  # only the first start after restoring does this
        assert client.db.setting("pause") is False


async def test_the_old_state_is_kept_until_somebody_deletes_it(source, empty):
    content = await made(source)
    other = Fernet.generate_key()
    async with opened(empty) as client:
        client.db.set_setting("password", hash_password("the other password"))
        client.db.insert("brands", name="Only here", created_at=at())
        client.cookies.set(COOKIE, app_module.Sessions(client.db).create())
        (empty.media_dir / "old.jpg").write_bytes(b"old picture")
        (empty.data_dir / "secret.key").write_bytes(other)
        assert (await ok(client.get("/api/backup")))["before"] is None
        client.db.insert("posts", brand_id=1, text="Mine", timezone="UTC", created_at=at(), updated_at=at())
        await restored(client, content)
    async with opened(empty) as client:
        old = empty.data_dir / "before-restore"
        assert (old / "secret.key").read_bytes() == other and files(old / "media") == {"old.jpg": b"old picture"}
        with closing(sqlite3.connect(old / "castwerk.db")) as con:
            assert ("Only here",) in con.execute("SELECT name FROM brands").fetchall()
        assert not (empty.media_dir / "old.jpg").exists() and len(client.db.all("SELECT * FROM accounts")) == 2
        await ok(client.post("/api/login", json={"password": PASSWORD}))
        overview = await ok(client.get("/api/backup"))
        assert overview["before"] == {"size": sum(map(len, files(old).values())), "accounts": 0, "posts": 1} and overview["restored"]["missed"] == 3
        await ok(client.delete("/api/backup/before"))
        assert not old.exists() and (await ok(client.get("/api/backup")))["before"] is None


async def test_without_pictures_and_videos(source, empty):
    size = await ok(source.get("/api/backup"))
    assert size["media"] == sum(map(len, files(source.config.media_dir).values()))
    small, large = await made(source, media=False), await made(source)
    assert 0 < len(large) - len(small) - size["media"] < 5000 and 0.5 < size["size"] / len(small) < 2
    assert (await ok(sent(source, small, params={"check": True})))["media"] is False
    original = files(source.config.media_dir)
    changed = next(iter(sorted(source.config.media_dir.iterdir())))
    changed.write_bytes(b"another file with the same name")
    await restored(source, small)
    async with opened(source.config) as client:  # on the same computer they are still there
        assert [item["id"] for item in client.db.all("SELECT id FROM media")] == [2, 3]
        assert files(source.config.media_dir) == {name: data for name, data in original.items() if name != changed.name}
    async with opened(empty) as client:
        await restored(client, small)
    async with opened(empty) as client:
        assert client.db.all("SELECT * FROM media") == [] and client.db.one("SELECT media FROM posts")["media"] == [1, 2]
        assert client.db.insert("media", name="new", file="new.jpg", kind="image", mime="", sha256="", created_at=at()) == 4  # never one of the old numbers


async def test_a_disk_without_links(source, monkeypatch):
    monkeypatch.setattr(backup.os, "link", lambda *_: (_ for _ in ()).throw(OSError(1, "Operation not permitted")))
    media = files(source.config.media_dir)
    await restored(source, await made(source, media=False))
    async with opened(source.config) as client:
        assert files(source.config.media_dir) == media and len(client.db.all("SELECT id FROM media")) == 3


async def test_a_file_deleted_during_the_download(source, empty):
    (source.config.media_dir / f"{3:032x}.png").write_bytes(bytes(3 * backup.PIECE))
    ready = await ok(source.post("/api/backup", json={"password": PASSWORD}))
    await ok(source.delete("/api/media/3"))
    content = (await source.get(ready["address"])).content
    assert len(content) == ready["size"]
    async with opened(empty) as client:
        # Zeros take the place of the file, up to the promised size. That their end is missing must be noticed too.
        await refused(sent(client, content[: -backup.PIECE]), 422, "damaged")
        await restored(client, content)
    async with opened(empty) as client:
        assert [item["id"] for item in client.db.all("SELECT id FROM media ORDER BY id")] == [1, 2] and len(files(empty.media_dir)) == 2


# ---------------------------------------------------------------- the key for the stored credentials


async def test_a_computer_with_a_key_of_its_own(source, empty, monkeypatch):
    source.db.set_setting("twitch", {"sealed": source.app.state.vault.seal({"secret": "live"}), "name": "me", "looks_like": "gAAAAA" + "x" * 80})
    content = await made(source)
    own = Fernet.generate_key().decode()
    monkeypatch.setenv("CASTWERK_SECRET_KEY", own)
    async with opened(empty) as client:
        await restored(client, content)
    async with opened(empty) as client:
        vault = client.app.state.vault
        assert vault.open(client.db.one("SELECT secrets FROM accounts")["secrets"]) == SECRETS
        twitch = client.db.setting("twitch")
        assert vault.open(twitch["sealed"]) == {"secret": "live"} and (twitch["name"], twitch["looks_like"]) == ("me", "gAAAAA" + "x" * 80)
        assert not (empty.data_dir / "secret.key").exists()


async def test_a_backup_of_a_computer_with_a_key_of_its_own(config, empty, samples, monkeypatch):
    monkeypatch.setenv("CASTWERK_SECRET_KEY", Fernet.generate_key().decode())
    async with opened(config) as client:
        fill(client, samples)
        content = await made(client)
        assert not (config.data_dir / "secret.key").exists()
    monkeypatch.delenv("CASTWERK_SECRET_KEY")
    async with opened(empty) as client:
        await restored(client, content)
    async with opened(empty) as client:
        assert client.app.state.vault.open(client.db.one("SELECT secrets FROM accounts")["secrets"]) == SECRETS


# ---------------------------------------------------------------- making it


async def test_only_with_the_password(source):
    for _ in range(4):
        await refused(source.post("/api/backup", json={"password": "a guess"}), 403, "password is wrong")
    await made(source)  # the right one starts the count again
    for _ in range(5):
        await refused(source.post("/api/backup", json={"password": "a guess"}), 403, "password is wrong")
    await refused(source.post("/api/backup", json={"password": PASSWORD}), 429, "five minutes")
    assert leftovers(source.config) == []


async def test_not_with_a_short_password(source):
    """CASTWERK_PASSWORD may be short. On this page the wrong attempts are counted, but nobody counts them for a file."""
    for password, answer in (("nine char", 422), ("ten chars!", 200)):
        source.db.set_setting("password", hash_password(password))
        reply = await source.post("/api/backup", json={"password": password})
        assert reply.status_code == answer and (answer == 200 or "too short" in reply.json()["detail"])


async def test_guesses_count_for_the_sign_in_too(source):
    for _ in range(5):
        await source.post("/api/backup", json={"password": "a guess"})
    for _ in range(3):
        await refused(source.post("/api/login", json={"password": "a guess"}), 401, "wrong password")
    await refused(source.post("/api/login", json={"password": PASSWORD}), 429, "five minutes")


async def test_the_address_works_once_and_only_for_who_asked(source, monkeypatch):
    address = (await ok(source.post("/api/backup", json={"password": PASSWORD})))["address"]
    mine = source.cookies[COOKIE]
    source.cookies.set(COOKIE, app_module.Sessions(source.db).create())
    await refused(source.get(address), 404, "expired")
    source.cookies.clear()
    await refused(source.get(address), 401, "sign in")
    source.cookies.set(COOKIE, mine)
    assert (await source.get(address)).status_code == 200
    await refused(source.get(address), 404, "expired")

    address = (await ok(source.post("/api/backup", json={"password": PASSWORD})))["address"]
    await ok(source.post("/api/backup", json={"password": PASSWORD}))  # a second one takes the place of the first
    await refused(source.get(address), 404, "expired")
    monkeypatch.setattr(backup, "LIFE", 0.05)
    address = (await ok(source.post("/api/backup", json={"password": PASSWORD})))["address"]
    await settled(lambda: not leftovers(source.config))  # with it go the copies of the profiles
    await refused(source.get(address), 404, "expired")


async def test_not_while_a_browser_runs(source):
    publisher, browsers = source.app.state.publisher, source.app.state.browsers

    async def no(words: str) -> None:
        await refused(source.post("/api/backup", json={"password": PASSWORD}), 409, words)
        assert leftovers(source.config) == []

    publisher._running[1] = None
    await no("publishing a post")
    publisher._running.clear()
    browsers.sessions[1] = SimpleNamespace(alive=True)
    await no("window of “Main” is open")
    async with browsers.lock(1):
        await no("using the browser of “Main”")
    browsers.sessions[1].alive = False
    await made(source)
    browsers.sessions.clear()
    async with browsers._starting:  # a window that is just opening
        waiting = asyncio.create_task(source.post("/api/backup", json={"password": PASSWORD}))
        await asyncio.sleep(0.4)
        assert not waiting.done()
        browsers.sessions[1] = SimpleNamespace(alive=True)
    await refused(waiting, 409, "is open")
    browsers.sessions.clear()
    # The window is gone, but its Chromium still writes cookies.
    closing_one = source.config.profiles_dir / "2"
    closing_one.mkdir()
    program = subprocess.Popen([sys.executable, "-c", "input()", f"--user-data-dir={closing_one}"], stdin=subprocess.PIPE)
    (closing_one / "SingletonLock").symlink_to(f"{socket.gethostname()}-{program.pid}")
    await no("still closing")
    program.communicate(b"\n")
    await made(source)


async def test_no_browser_starts_while_the_profiles_are_copied(source, monkeypatch):
    browsers = source.app.state.browsers
    copying, go_on = threading.Event(), threading.Event()
    copy = backup._copy_state

    def slow(*args):
        copying.set()
        assert go_on.wait(5)
        copy(*args)

    screens = []

    async def screen(*_args):
        screens.append(1)
        raise OSError("no screen here")

    monkeypatch.setattr(backup, "_copy_state", slow)
    monkeypatch.setattr(browsers, "available", lambda: True)
    monkeypatch.setattr(browsers, "_start_screen", screen)
    making = asyncio.create_task(source.post("/api/backup", json={"password": PASSWORD}))
    await settled(copying.is_set)
    window = asyncio.create_task(browsers.open_for_human(1, "https://example.com"))
    await refused(source.post("/api/backup", json={"password": PASSWORD}), 409, "another backup")
    await asyncio.sleep(0.05)
    assert not screens
    go_on.set()
    ready = await ok(making)
    with pytest.raises(OSError):
        await window
    assert screens == [1]  # it could go on before the download has even begun
    assert (await source.get(ready["address"])).status_code == 200


async def test_not_enough_space(source, empty, ended, monkeypatch):
    content = await made(source)
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda _folder: SimpleNamespace(free=backup.SPARE + 1000))
    await refused(source.post("/api/backup", json={"password": PASSWORD}), 507, "not enough disk space")
    async with opened(empty) as client:
        for more in ({}, {"params": {"check": True}}):
            await refused(sent(client, content, **more), 507, "not enough disk space")
        monkeypatch.undo()
        monkeypatch.setattr(backup, "_write", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        await refused(sent(client, content), 507, "disk is full")
    assert leftovers(source.config) == leftovers(empty) == ended == []


def test_a_large_backup_needs_little_memory(tmp_path):
    large = tmp_path / "large.mp4"
    with large.open("wb") as file:
        file.truncate(60 * backup.PIECE)
    entries = [("media/large.mp4", large.stat().st_size, large), ("media/gone.mp4", 20 * backup.PIECE, tmp_path / "gone.mp4")]
    key, head = backup.new_head(PASSWORD)
    tracemalloc.start()
    size = sum(map(len, backup.seal(backup._tar(entries), key, head)))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert size == backup._sealed_size(backup._tar_size(entries)) > 80 * backup.PIECE and peak < 8 * backup.PIECE


@pytest.mark.parametrize("size", [0, 1, backup.PIECE - 1, backup.PIECE, backup.PIECE + 1, 2 * backup.PIECE])
def test_sealing_and_opening(size):
    plain = os.urandom(size)
    sealed = b"".join(backup.seal([plain], *backup.new_head(PASSWORD)))
    assert len(sealed) == backup._sealed_size(size)

    def read(content: bytes) -> bytes:
        file = io.BytesIO(content)
        source = backup.Opened(lambda: file.read(70_001), PASSWORD)
        found = source.read(size + 1)
        source.finish()
        return found

    assert read(sealed) == plain
    full = backup.PIECE + backup.TAG
    for cut in {len(sealed) - 1, len(sealed) - backup.TAG, backup.HEAD.size, backup.HEAD.size + full} - {len(sealed)}:
        if cut < len(sealed):
            with pytest.raises(backup.BackupError, match="damaged"):
                read(sealed[:cut])
    with pytest.raises(backup.BackupError, match="damaged"):
        read(sealed + b"x")


# ---------------------------------------------------------------- files that must not be restored


def crafted(entries: list[tuple], password: str = PASSWORD) -> bytes:
    return b"".join(backup.seal([b"".join(part for entry in entries for part in member(*entry)) + bytes(1024)], *backup.new_head(password)))


def member(name: str, content: bytes, kind: bytes = tarfile.REGTYPE, link: str = ""):
    info = tarfile.TarInfo(name)
    info.size, info.type, info.linkname = len(content), kind, link
    return info.tobuf(tarfile.GNU_FORMAT), content, bytes(-len(content) % 512)


@pytest.fixture
def parts(tmp_path) -> dict[str, bytes]:
    """The smallest content that can be restored."""
    with closing(Database(tmp_path / "parts.db")) as db:
        db.set_setting("password", hash_password(PASSWORD))
    return {"castwerk.db": (tmp_path / "parts.db").read_bytes(), "secret.key": Fernet.generate_key()}


def packed(parts: dict[str, bytes], extra: list[tuple] = (), schema: int = len(SCHEMA), listed: dict | None = None, **more) -> bytes:
    sizes = {name: len(content) for name, content in parts.items()} | (listed or {})
    manifest = {"made_at": at(), "castwerk": "0", "schema": schema, "media": True, "accounts": 0, "posts": 0, "size": sum(sizes.values()), **more}
    lists = [("manifest.json", json.dumps(manifest).encode()), ("files.json", json.dumps(sizes).encode())]
    return crafted([*lists, *parts.items(), *extra])


async def rejected(config: Config, content: bytes, status: int, words: str, password: str = PASSWORD) -> None:
    async with opened(config) as client:
        await refused(sent(client, content, password), status, words)
    assert leftovers(config) == []


async def test_the_crafted_files_would_work(parts, empty, ended):
    async with opened(empty) as client:
        await restored(client, packed(parts))
    assert ended == [1]


async def test_damaged_files_change_nothing(source, ended):
    content, before = await made(source), files(source.config.data_dir)
    head, middle = backup.HEAD.size, len(content) // 2
    for bad in (content[:-1], content[:middle], content[: head + 5], content[:head], content + b"\0"):
        await refused(sent(source, bad), 422, "damaged or incomplete")
    for place in (9, 30, head, middle, len(content) - 1):
        bad = bytearray(content)
        bad[place] ^= 1
        reply = await sent(source, bytes(bad))
        assert reply.status_code in (403, 422), place
    reply = await source.post("/api/restore", content=content, headers={"X-Backup-Password": "%FF"})
    assert reply.status_code == 422 and "not readable" in reply.text
    for bad in (b"", b"PK\3\4 a zip file" * 50, content[: head - 1]):
        await refused(sent(source, bad), 422, "not a backup of Castwerk")
    await refused(sent(source, content, "another password"), 403, "does not open")
    await refused(sent(source, content, "another password", params={"check": True}), 403, "does not open")
    assert files(source.config.data_dir) == before and not ended and leftovers(source.config) == []


@pytest.mark.parametrize("name", [
    "../outside", "/outside", "media/../../outside", "media/..", "media/a/b", "media/.hidden", "profiles/1/../../../outside", "profiles/x/a", "profiles/1",
    "profiles/1//a", "profiles/1/./a", "castwerk.db-wal", "run/lock", "before-restore/x", "media\\..\\outside", "",
])
async def test_unexpected_names(parts, empty, tmp_path, name):
    name = f"{tmp_path}/outside" if name == "/outside" else name  # an absolute one, but never outside of this test
    await rejected(empty, packed({**parts, name: b"x"}), 422, "damaged")
    assert not list(tmp_path.rglob("outside"))


@pytest.mark.parametrize("kind", [
    tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE, tarfile.FIFOTYPE, tarfile.DIRTYPE, tarfile.GNUTYPE_SPARSE, tarfile.XHDTYPE,
])
async def test_only_files(parts, empty, kind):
    await rejected(empty, packed(parts, [("media/a.jpg", b"", kind, "/etc/passwd")], listed={"media/a.jpg": 0}), 422, "damaged")


async def test_the_list_has_to_be_right(parts, empty):
    for bad in (
        packed(parts, [("media/a.jpg", b"not on the list")]),
        packed(parts, [("secret.key", parts["secret.key"])]),  # twice
        packed(parts, listed={"media/a.jpg": 5}),  # never comes
        packed(parts, [("media/a.jpg", b"123")], listed={"media/a.jpg": 5}),
        packed(parts, [("profiles/1/a", b"")], listed={"profiles/1/a": 5}),  # only pictures and videos may be missing
        packed(parts, size=1), packed(parts, size="much"), packed(parts, made_at="soon"),
        packed({"castwerk.db": parts["castwerk.db"]}), packed({"secret.key": parts["secret.key"]}),
        packed({**parts, "secret.key": b"no key"}), packed({**parts, "castwerk.db": b"no database" * 99}),
        crafted([("manifest.json", b"[]")]), crafted([("manifest.json", b"{")]), crafted([("other.json", b"{}")]), crafted([]),
    ):
        await rejected(empty, bad, 422, "damaged")


async def test_a_broken_database(parts, empty, tmp_path):
    with closing(sqlite3.connect(tmp_path / "parts.db")) as con:
        con.executescript("DELETE FROM settings;")
    await rejected(empty, packed({**parts, "castwerk.db": (tmp_path / "parts.db").read_bytes()}), 422, "damaged")  # anybody could choose a password
    broken = bytearray(parts["castwerk.db"])
    broken[4096 * 3 : 4096 * 5] = os.urandom(4096 * 2)
    await rejected(empty, packed({**parts, "castwerk.db": bytes(broken)}), 422, "damaged")


async def test_the_library_cannot_lead_out_of_its_folder(parts, empty, tmp_path):
    with closing(sqlite3.connect(tmp_path / "parts.db")) as con:
        for file in ("../castwerk.db", "../secret.key", "/etc/passwd"):
            con.execute("INSERT INTO media(name, file, kind, mime, sha256, created_at) VALUES ('a', ?, 'image', 'image/png', '', '')", (file,))
        con.commit()
    async with opened(empty) as client:
        await restored(client, packed({**parts, "castwerk.db": (tmp_path / "parts.db").read_bytes()}))
    async with opened(empty) as client:
        assert client.db.all("SELECT * FROM media") == []


async def test_backups_of_other_versions(parts, empty, tmp_path, monkeypatch):
    await rejected(empty, packed(parts, schema=len(SCHEMA) + 1), 422, "newer version")
    with closing(sqlite3.connect(tmp_path / "parts.db")) as con:
        con.execute(f"PRAGMA user_version={len(SCHEMA) + 1}")
    await rejected(empty, packed({**parts, "castwerk.db": (tmp_path / "parts.db").read_bytes()}), 422, "newer version")
    monkeypatch.setattr(backup, "FORMAT", 2)
    content = packed(parts)
    monkeypatch.setattr(backup, "FORMAT", 1)
    await rejected(empty, content, 422, "newer version")

    path = tmp_path / "old.db"  # made before the last change of the database
    with closing(sqlite3.connect(path)) as con:
        con.executescript("".join(f"BEGIN;{script};PRAGMA user_version={n};COMMIT;" for n, script in enumerate(SCHEMA[:4], start=1)))
        con.execute("INSERT INTO settings VALUES ('password', ?)", (json.dumps(hash_password(PASSWORD)),))
        con.commit()
    async with opened(empty) as client:
        await restored(client, packed({**parts, "castwerk.db": path.read_bytes()}, schema=4))
    async with opened(empty) as client:
        assert client.db.one("PRAGMA user_version")["user_version"] == len(SCHEMA)
        await ok(client.post("/api/login", json={"password": PASSWORD}))


async def test_a_foreign_file_cannot_eat_all_memory(parts, empty, monkeypatch):
    for numbers in ((30, 8, 1), (20, 8, 1), (10, 255, 255), (17, 255, 1), (0, 8, 1), (10, 0, 1)):
        head = backup.HEAD.pack(backup.MAGIC, 1, *numbers, bytes(16), bytes(16))
        await rejected(empty, head + bytes(100), 422, "damaged")


# ---------------------------------------------------------------- who may do it


async def test_an_empty_installation_only_under_a_local_name(source, empty):
    content = await made(source)
    async with opened(empty, host="evil.example") as client:
        for more in ({}, {"params": {"check": True}}):
            await refused(sent(client, content, **more), 403, "localhost")
        await refused(decided(client, "a guess"), 403, "localhost")
    async with opened(empty) as client:
        assert (await client.post("/api/restore", content=content, headers={"X-Castwerk": "0"})).status_code == 403
        client.db.set_setting("password", hash_password("chosen by somebody"))
        for more in ({}, {"params": {"check": True}}):
            await refused(sent(client, content, **more), 401, "sign in")
        for method, path in (("GET", "/api/backup"), ("POST", "/api/backup"), ("GET", "/api/backup/x"), ("POST", "/api/backup/before"), ("DELETE", "/api/backup/before")):
            await refused(client.request(method, path), 401, "sign in")
    assert leftovers(empty) == []


async def test_a_password_chosen_during_the_upload(source, empty, ended):
    content = await made(source)
    async with opened(empty) as client:
        async def upload():
            yield content[:5000]
            client.db.set_setting("password", hash_password("chosen by somebody"))
            yield content[5000:]

        await refused(sent(client, upload()), 409, "in the meantime")
    assert leftovers(empty) == ended == []


async def test_a_key_for_scripts_may_do_none_of_it(source, empty):
    key = (await ok(source.post("/api/keys", json={"name": "script"})))["key"]
    script = {"Authorization": f"Bearer {key}"}
    for method, path in (
        ("GET", "/api/backup"), ("POST", "/api/backup"), ("GET", "/api/backup/x"), ("POST", "/api/backup/before"), ("DELETE", "/api/backup/before"),
        ("POST", "/api/restore"), ("POST", "/api/restore/now"),
    ):
        await refused(source.request(method, path, headers=script, json={"token": "x"} if path.endswith("now") else None), 403, "API key cannot")
    assert "/api/restore" in OPEN_PATHS and not any(path.startswith("/api/backup") for path in OPEN_PATHS)


# ---------------------------------------------------------------- the upload


async def test_the_upload_goes_straight_to_the_disk(source, empty):
    (source.config.media_dir / f"{1:032x}.jpg").write_bytes(os.urandom(6 * backup.PIECE))
    content = await made(source)
    seen = []
    async with opened(empty) as client:
        async def upload():
            for start in range(0, len(content), 100_000):
                yield content[start : start + 100_000]
                await asyncio.sleep(0)
                seen.append(any(empty.data_dir.glob("restore-part-*/new/profiles/1/Local State")))

        await restored(client, upload())
    assert not seen[0] and seen[-5]


async def test_an_upload_that_stops(source, empty, ended):
    content = await made(source)
    app = create_app(empty)
    messages = iter([{"type": "http.request", "body": content[:9000], "more_body": True}, {"type": "http.disconnect"}])

    async def receive():
        return next(messages, {"type": "http.disconnect"})

    async def send(_message):
        pass

    headers = [(b"host", b"localhost"), (b"x-castwerk", b"1"), (b"x-backup-password", quote(PASSWORD).encode())]
    scope = {"type": "http", "http_version": "1.1", "scheme": "http", "method": "POST", "path": "/api/restore", "query_string": b"", "headers": headers}
    await app(scope, receive, send)
    app.state.db.close()
    assert leftovers(empty) == ended == []


async def test_one_after_the_other(source, empty, ended, monkeypatch):
    content = await made(source)
    source.app.state.publisher._running[1] = None
    await refused(sent(source, content), 409, "publishing a post")
    source.app.state.publisher._running.clear()
    monkeypatch.setattr(backup.os.path, "ismount", lambda path: str(path).endswith("media"))
    await refused(sent(source, content), 409, "“media” is a drive")
    monkeypatch.undo()
    monkeypatch.setattr(backup, "end_process", lambda: ended.append(1))
    async with opened(empty) as client:
        entered = asyncio.Event()

        async def upload():
            yield content[:5000]
            entered.set()
            await asyncio.sleep(0.05)
            yield content[5000:]

        signed_in(client)
        first = asyncio.create_task(sent(client, upload()))
        await entered.wait()
        mine = client.cookies[COOKIE]
        signed_in(client)  # another browser
        for more in ({}, {"params": {"check": True}}):  # it hears that before the long upload
            await refused(sent(client, content, **more), 409, "Another browser")
        for method in ("POST", "DELETE"):
            await refused(client.request(method, "/api/backup/before"), 409, "already")
        client.cookies.set(COOKIE, mine)
        await ok(decided(client, (await ok(first))["token"]))
        for more in ({}, {"params": {"check": True}}):
            await refused(sent(client, content, **more), 409, "about to restart")
        await refused(client.post("/api/backup/before"), 409, "about to restart")
        await refused(client.delete("/api/backup/before"), 409, "already")


async def test_a_post_may_finish_before_the_restart(ended, monkeypatch):
    publisher = SimpleNamespace(_running={1: None})

    async def nap(_seconds):
        assert not ended
        publisher._running.clear()

    monkeypatch.setattr(backup.asyncio, "sleep", nap)
    await backup._restart(publisher)
    assert ended == [1]


async def test_an_upload_that_falls_silent(source, empty, monkeypatch):
    content = await made(source)
    monkeypatch.setattr(backup, "SILENCE", 0.1)
    async with opened(empty) as client:
        async def upload(pause: float):
            for start in range(0, len(content), len(content) // 4):
                yield content[start : start + len(content) // 4]
                await asyncio.sleep(pause)

        await refused(sent(client, upload(30)), 408, "Nothing has arrived")
        assert leftovers(empty) == []
        await ok(sent(client, upload(0.05)))  # slow, but not dead


async def test_a_new_upload_takes_the_place_of_the_old_one(source, empty):
    content = await made(source)
    async with opened(empty) as client:
        entered = asyncio.Event()

        async def dead():
            yield content[:5000]
            entered.set()
            await asyncio.sleep(30)

        for more in ({"params": {"check": True}}, {}):  # looking into another file is enough
            entered.clear()
            first = asyncio.create_task(sent(client, dead()))
            await entered.wait()
            found = await ok(sent(client, content, **more))
            await refused(first, 409, "newer upload")
        [folder] = leftovers(empty)
        again = await ok(sent(client, content))  # also when the one before was complete
        assert folder not in leftovers(empty) and len(leftovers(empty)) == 1
        await refused(decided(client, found["token"]), 404, "not waiting")
        await ok(decided(client, again["token"]))


async def test_an_upload_that_failed_is_in_nobodys_way(source):
    content = await made(source)
    await refused(sent(source, content[:-1]), 422, "damaged")
    signed_in(source)  # another browser
    await ok(sent(source, content))


# ---------------------------------------------------------------- the decision


async def test_nothing_happens_without_the_decision(source, empty, ended, monkeypatch):
    content, before = await made(source), files(source.config.data_dir)
    about = await ok(sent(source, content))
    assert (about["accounts"], about["posts"], about["media"]) == (2, 1, True)
    assert not ended and [name[:13] for name in leftovers(source.config)] == ["restore-part-"]
    monkeypatch.setattr(backup, "PATIENCE", 0.05)
    late = await ok(sent(source, content))
    await settled(lambda: not leftovers(source.config))  # the page was closed
    await refused(decided(source, late["token"]), 404, "not waiting")
    monkeypatch.undo()
    await ok(sent(source, content))
    backup.finish_restore(source.config)  # a restart
    assert leftovers(source.config) == [] and {**files(source.config.data_dir), "run/lock": b""} == {**before, "run/lock": b""}


async def test_only_who_uploaded_it_can_decide_and_only_once(source, ended):
    token = (await ok(sent(source, await made(source))))["token"]
    mine = source.cookies[COOKIE]
    signed_in(source)
    await refused(decided(source, token), 404, "not waiting")
    source.cookies.clear()
    await refused(decided(source, token), 401, "sign in")
    source.cookies.set(COOKIE, mine)
    await refused(decided(source, "a guess"), 404, "not waiting")
    assert not ended
    assert await ok(decided(source, token)) == {"restarts": backup.in_container(), "keeps_password": False}
    await refused(decided(source, token), 404, "not waiting")
    assert ended == [1]


# ---------------------------------------------------------------- the way back


async def test_the_way_back(source, empty, samples, ended):
    """Somebody restores the wrong backup, and then goes back and forth."""
    wrong = await made(source)
    async with opened(empty) as client:
        signed_in(client)
        for name in ("Only here", "And this"):
            client.db.insert("brands", name=name, created_at=at())
        client.db.insert("accounts", brand_id=1, platform="discord", label="Mine", created_at=at())
        client.db.insert("posts", brand_id=1, text="Meanwhile", created_at=at(), updated_at=at())
        client.db.insert("targets", post_id=1, account_id=1, post_type="message", status="queued", due_at=at(seconds=-1))
        key = (await ok(client.post("/api/keys", json={"name": "script"})))["key"]
        (empty.media_dir / "own.jpg").write_bytes(b"own picture")
        profile(empty, 7)
        await refused(client.post("/api/backup/before"), 404, "not there any more")
        own, first = files(empty.profiles_dir), (await ok(client.get("/api/state")))["installation"]
        await restored(client, wrong)
    async with opened(empty) as client:
        assert len(client.db.all("SELECT * FROM accounts")) == 2 and not (empty.media_dir / "own.jpg").exists()
        signed_in(client)
        second = (await ok(client.get("/api/state")))["installation"]
        client.db.set_setting("pause", False)
        client.app.state.publisher._running[1] = None
        await refused(client.post("/api/backup/before"), 409, "publishing a post")
        client.app.state.publisher._running.clear()
        assert set(await ok(client.post("/api/backup/before"))) == {"restarts", "keeps_password"} and ended == [1, 1]
        assert len(client.db.all("SELECT * FROM accounts")) == 2  # nothing has changed until the restart
    async with opened(empty, dict(client.cookies)) as client:
        assert [brand["name"] for brand in client.db.all("SELECT name FROM brands")] == ["My brand", "Only here", "And this"]
        assert files(empty.media_dir) == {"own.jpg": b"own picture"} and files(empty.profiles_dir) == own
        assert leftovers(empty) == ["before-restore"] and len(files(empty.data_dir / "before-restore" / "media")) == 3
        # What went out in the meantime is not known here, so everything is as calm as after a restore.
        assert client.db.setting("pause") is True and client.db.setting("restored") == {"made_at": None, "missed": 1}
        assert client.db.one("SELECT status FROM targets")["status"] == "missed" and client.db.all("SELECT * FROM sessions") == []
        assert (await client.get("/api/posts", headers={"Authorization": f"Bearer {key}"})).status_code == 200  # the keys are those of this state
        signed_in(client)
        third = (await ok(client.get("/api/state")))["installation"]
        assert first and second and third and len({first, second, third}) == 3
        await ok(client.post("/api/backup/before"))
    async with opened(empty) as client:
        assert len(client.db.all("SELECT * FROM accounts")) == 2 and len(files(empty.media_dir)) == 3


async def test_a_deleted_old_state_is_gone_at_once(source, monkeypatch):
    """The power goes out while it is deleted. A half of it must not be offered as the way back."""
    await restored(source, await made(source))
    source.db.close()
    async with opened(source.config) as client:
        signed_in(client)
        assert (await ok(client.get("/api/backup")))["before"]
        monkeypatch.setattr(backup.shutil, "rmtree", lambda *_args, **_more: None)
        await ok(client.delete("/api/backup/before"))
        monkeypatch.undo()
        assert (await ok(client.get("/api/backup")))["before"] is None
        await refused(client.post("/api/backup/before"), 404, "not there any more")
    backup.finish_restore(source.config)
    assert leftovers(source.config) == []


# ---------------------------------------------------------------- putting it in place


def snapshot(config: Config) -> dict[str, bytes]:
    kept = files(config.data_dir)
    return {name: data for name, data in kept.items() if name.split("/")[0] in backup.STATE and not name.startswith("castwerk.db")}


@pytest.mark.parametrize("back", [False, True])
async def test_interrupted_at_any_moment(source, tmp_path, monkeypatch, back):
    """The power goes out before each single step. The next start must end in the new state, with the old one kept."""
    content = await made(source)
    before, brands = {name: data for name, data in snapshot(source.config).items() if data != b"rubbish"}, 2
    source.db.insert("brands", name="After the backup", created_at=at())
    (source.config.media_dir / "later.jpg").write_bytes(b"later")
    (source.config.data_dir / "selectors.json").unlink()
    old = snapshot(source.config)
    await restored(source, content)
    source.db.close()
    if back:
        async with opened(source.config) as client:
            signed_in(client)
            await ok(client.post("/api/backup/before"))
        before, old, brands = old, before, 3
    steps = 0

    class PowerCut(BaseException):
        pass

    def fragile(real):
        def step(*args, **more):
            nonlocal steps
            if steps == 0:
                raise PowerCut
            steps -= 1
            return real(*args, **more)
        return step

    for number in range(1, 40):
        data = tmp_path / f"copy{number}"
        shutil.copytree(source.config.data_dir, data, symlinks=True)
        steps = number - 1
        with monkeypatch.context() as patch:
            for owner, name in ((Path, "rename"), (Path, "replace"), (Path, "mkdir"), (backup.shutil, "rmtree"), (backup, "_calm")):
                patch.setattr(owner, name, fragile(getattr(owner, name)))
            config = object.__new__(Config)
            config.data_dir = data
            try:
                backup.finish_restore(config)
                finished = True
            except PowerCut:
                finished = False
        config = Config(data_dir=data, web_dir=data)  # makes the empty folders again, like every start
        backup.finish_restore(config)
        assert snapshot(config) == before, number
        kept = files(data / "before-restore")
        assert {name: value for name, value in kept.items() if not name.startswith("castwerk.db")} == old, number
        with closing(Database(data / "castwerk.db")) as db, closing(sqlite3.connect(data / "before-restore" / "castwerk.db")) as past:
            assert len(db.all("SELECT * FROM brands")) == brands and db.setting("pause") and db.setting("restored")["missed"] == 3
            assert past.execute("SELECT COUNT(*) FROM brands").fetchone() == (5 - brands,)
        assert leftovers(config) == ["before-restore"]
        shutil.rmtree(data)
        if finished:
            break
    assert finished and number > 15


async def test_interrupted_while_tidying_up(source, monkeypatch):
    """Everything is in place already, and the power goes out while the rest is deleted."""
    class PowerCut(BaseException):
        pass

    def half(folder, *_args, **_more):
        for file in Path(folder).glob("*.json"):
            file.unlink()
            raise PowerCut

    await restored(source, await made(source))
    source.db.close()
    with monkeypatch.context() as patch:
        patch.setattr(backup.shutil, "rmtree", half)
        with pytest.raises(PowerCut):
            backup.finish_restore(source.config)
    async with opened(source.config) as client:
        assert client.db.setting("restored")["missed"] == 3 and leftovers(source.config) == ["before-restore"]


async def test_an_interrupted_upload_leaves_the_old_state(source):
    before = files(source.config.data_dir)
    for name in ("restore-part-1", "backup-part-1"):
        (source.config.data_dir / name / "new").mkdir(parents=True)
        (source.config.data_dir / name / "new" / "castwerk.db").write_bytes(b"half")
    backup.finish_restore(source.config)
    assert leftovers(source.config) == [] and {**files(source.config.data_dir), "run/lock": b""} == {**before, "run/lock": b""}


async def test_never_below_a_running_server(source):
    await restored(source, await made(source))
    before = files(source.config.data_dir)
    async with source.app.router.lifespan_context(source.app):
        with pytest.raises(RuntimeError, match="already running"):
            backup.finish_restore(source.config)
        assert (source.config.data_dir / "restore-ready" / "new" / "castwerk.db").exists() and "restore-ready/new/secret.key" in before


# ---------------------------------------------------------------- by hand


async def test_opening_by_hand(source, tmp_path, monkeypatch, capsys):
    file, folder = tmp_path / "copy.castwerk", tmp_path / "opened"
    file.write_bytes(await made(source))

    def run(password: str) -> None:
        monkeypatch.setattr(backup.getpass, "getpass", lambda _question: password)
        monkeypatch.setattr(sys, "argv", ["backup", "open", str(file), str(folder)])
        mask = os.umask(0)
        os.umask(mask)
        try:
            backup.main()
        finally:
            os.umask(mask)

    with pytest.raises(SystemExit, match="does not open"):
        run("wrong")
    assert list(folder.iterdir()) == []
    run(PASSWORD)
    assert str(folder) in capsys.readouterr().out
    assert files(folder / "media") == files(source.config.media_dir)
    async with opened(Config(data_dir=folder, web_dir=folder)) as client:  # it can be used as it is, and nothing goes out by itself
        assert client.app.state.vault.open(client.db.one("SELECT secrets FROM accounts")["secrets"]) == SECRETS and client.db.setting("pause")
    with pytest.raises(SystemExit, match="not empty"):
        run(PASSWORD)
    assert (folder / "castwerk.db").exists()
    file.write_bytes(file.read_bytes()[:-1])
    folder = tmp_path / "third"
    with pytest.raises(SystemExit, match="damaged"):
        run(PASSWORD)


# ---------------------------------------------------------------- the interface


async def choose(page, content: bytes) -> None:
    await page.goto("/#/settings")
    await page.get_by_role("button", name="Choose a backup").click()
    await page.get_by_label("Backup file").set_input_files({"name": "a.castwerk", "mimeType": "application/octet-stream", "buffer": content})
    await page.get_by_label("Password of the backup").fill(PASSWORD)
    await page.get_by_role("button", name="Next").click()


async def pause(page, on: bool) -> None:
    """As in another tab. This one hears of it and loads the settings and the state again."""
    content = {"method": "PUT", "body": json.dumps({"pause": on}), "headers": {**HEADER, "Content-Type": "application/json"}}
    await page.evaluate("(content) => fetch('/api/settings', content)", content)


async def test_stopping_at_the_last_moment(parts, config, interface, ended, monkeypatch):  # noqa: F811
    """Everything has arrived, only the disk is slow."""
    go_on = threading.Event()
    monkeypatch.setattr(backup.os, "sync", lambda: go_on.wait(10))
    async with browser(config, interface) as page:
        await choose(page, packed(parts))
        await expect(page.get_by_text("API keys and the script for OBS stop working")).to_be_visible()
        await expect(page.get_by_text("This deletes the state that is still kept")).to_have_count(0)
        for way in ("button", "Escape"):
            await page.get_by_role("button", name="Replace everything").click()
            await expect(page.get_by_text("Almost done")).to_be_visible()
            if way == "Escape":
                page.once("dialog", lambda dialog: asyncio.ensure_future(dialog.accept()))
                await page.keyboard.press("Escape")
            else:
                await page.get_by_role("button", name="Stop the upload").click()
            go_on.set()
            await asyncio.sleep(0.5)
            assert not ended and not (config.data_dir / "restore-ready").exists()
            go_on.clear()
        go_on.set()
        await choose(page, packed(parts))
        await page.get_by_role("button", name="Replace everything").click()
        await expect(page.get_by_text("The backup is complete and everything in it is fine.")).to_be_visible()
        await settled(lambda: ended == [1])


async def test_the_way_back_in_the_settings(parts, config, interface, ended):  # noqa: F811
    (config.data_dir / "before-restore").mkdir()
    (config.data_dir / "before-restore" / "castwerk.db").write_bytes(parts["castwerk.db"])
    async with browser(config, interface) as page:
        await choose(page, packed(parts))
        await expect(page.get_by_text("This deletes the state that is still kept")).to_contain_text("Accounts: 0, posts: 0.")
        await page.keyboard.press("Escape")
        page.once("dialog", lambda dialog: asyncio.ensure_future(dialog.accept()))
        await page.get_by_role("button", name="Bring back the kept state").click()
        await expect(page.get_by_role("dialog", name="Bring back the kept state")).to_be_visible()
        await settled(lambda: ended == [1])
        page.db.run("DELETE FROM sessions")  # as after the restart
        await expect(page.get_by_text("The kept state is back.")).to_be_visible()


async def test_the_answer_to_the_decision_gets_lost(parts, config, interface, ended):  # noqa: F811
    """It has arrived, so the page must not offer to try again."""
    async def lose(route):
        await route.fetch()
        await route.abort()

    async with browser(config, interface) as page:
        await page.route("**/api/restore/now", lose)
        await choose(page, packed(parts))
        await page.get_by_role("button", name="Replace everything").click()
        await expect(page.get_by_text("The connection broke off. Looking whether")).to_be_visible()
        await settled(lambda: ended == [1])
        page.db.run("DELETE FROM sessions")  # as after the restart
        await expect(page.get_by_label("Password", exact=True)).to_be_visible()
        await expect(page.get_by_text("The backup is in place. Sign in with the password it was made with, or")).to_be_visible()


async def test_the_note_about_the_restore(config, interface):  # noqa: F811
    async with browser(config, interface) as page:
        page.db.set_setting("pause", True)
        keys, back = "Make new ones if you used them", "The kept state was brought back."
        for made_at, words, others in ((at(), keys, back), (None, back, keys)):
            page.db.set_setting("restored", {"made_at": made_at, "missed": 3})
            await page.goto("/#/plan")
            await page.goto("/#/settings")
            await expect(page.get_by_text(words)).to_be_visible()
            await expect(page.get_by_text(others)).to_have_count(0)
        for on in (False, True):  # weeks later, on the same page
            await pause(page, on)
            await expect(page.get_by_text("Paused.")).to_have_count(int(on))
            await expect(page.get_by_text(back)).to_have_count(0)


async def test_no_tab_mixes_up_two_states(config, interface, samples):  # noqa: F811
    """The same numbers mean other posts and pictures after a restore."""
    async with browser(config, interface) as page:
        page.db.insert("accounts", brand_id=1, platform="discord", label="Mine", status="connected", created_at=at())
        media = page.db.insert("media", name="a.jpg", file="a.jpg", kind="image", mime="image/jpeg", sha256="", created_at=at())
        shutil.copy(samples / "wide.jpg", config.media_dir / "a.jpg")
        first = page.db.setting("installation")
        await page.goto(f"/#/compose?media={media}")
        await page.get_by_label("Text", exact=True).fill("Not saved yet")
        picture = page.locator(f'img[src="/api/media/{media}/thumb?{first}"]')
        await page.goto("/#/media")
        await expect(picture).to_be_visible()
        await page.goto("/#/compose")
        await expect(page.get_by_label("Text", exact=True)).to_have_value("Not saved yet")
        page.db.set_setting("installation", "another")
        # The tab is still open and signed in, because somebody has restored a backup in another one.
        await pause(page, True)
        await expect(page.get_by_label("Text", exact=True)).to_have_value("")
        await page.goto("/#/media")
        await expect(page.locator(f'img[src="/api/media/{media}/thumb?another"]')).to_be_visible()
    assert [file.name for file in (WEB / "src").rglob("*.ts*") if "/api/media/" in file.read_text()] == ["installation.ts"]


# ---------------------------------------------------------------- the real server


def test_the_real_server_ends_itself_and_starts_with_the_backup(tmp_path, samples):
    """With the real numbers for scrypt, over a real connection, into an empty data directory."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    alone = {name: value for name, value in os.environ.items() if "proxy" not in name.lower() and not name.startswith("CASTWERK_")}

    def start(folder: str) -> subprocess.Popen:
        env = {**alone, "CASTWERK_DATA": str(tmp_path / folder), "CASTWERK_WEB": str(tmp_path), "CASTWERK_PORT": str(port)}
        program = subprocess.Popen([sys.executable, "-m", "castwerk"], env=env, cwd=Path(backup.__file__).parents[1])
        for _ in range(200):
            try:
                if httpx.get(f"{base}/api/health", trust_env=False).status_code == 200:
                    return program
            except httpx.HTTPError:
                threading.Event().wait(0.05)
        raise AssertionError("the server did not start")

    programs = []
    try:
        with httpx.Client(base_url=base, headers=HEADER, trust_env=False, timeout=30) as client:
            programs.append(start("first"))
            assert client.post("/api/setup", json={"password": PASSWORD}).status_code == 200
            assert client.post("/api/media", params={"name": "wide.mp4"}, content=(samples / "wide.mp4").read_bytes()).status_code == 200
            ready = client.post("/api/backup", json={"password": PASSWORD}).json()
            with client.stream("GET", ready["address"]) as reply, (tmp_path / ready["name"]).open("wb") as out:
                for part in reply.iter_bytes():
                    out.write(part)
            assert (tmp_path / ready["name"]).stat().st_size == ready["size"]
            programs[-1].send_signal(signal.SIGTERM)
            programs[-1].wait(10)

            programs.append(start("second"))
            with (tmp_path / ready["name"]).open("rb") as file:
                answer = client.post("/api/restore", content=file, headers={"X-Backup-Password": quote(PASSWORD)})
            assert answer.status_code == 200, answer.text
            answer = client.post("/api/restore/now", json={"token": answer.json()["token"]})
            assert answer.status_code == 200 and set(answer.json()) == {"restarts", "keeps_password"}, answer.text
            programs[-1].wait(15)  # it ends by itself
            programs.append(start("second"))
            client.cookies.clear()
            assert client.post("/api/login", json={"password": PASSWORD}).status_code == 200
            [item] = client.get("/api/media").json()
            assert client.get(f"/api/media/{item['id']}/file").content == (samples / "wide.mp4").read_bytes()
            assert client.get("/api/state").json()["pause"] is True
    finally:
        for program in programs:
            program.kill()
            program.wait()
