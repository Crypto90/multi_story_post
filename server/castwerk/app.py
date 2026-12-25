"""The web application: JSON API, live events, live browser window and the static web interface."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import ipaddress
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from starlette.requests import ClientDisconnect

from . import __version__, backup, checkup, clock, desktop, live
from .browser import BrowserBusy, BrowserError, Browsers
from .compose import check_target
from .config import Config
from .db import Database
from .events import Bus
from .keys import ApiKeys, bearer
from .keys import allowed as key_allowed
from .language import CODES, HEADER, tr
from .language import current as current_language
from .media import IMAGE_TYPES, MB, MIMES, PHOTO_TYPES, MediaError, Pipeline, photo_to_jpeg, probe, thumbnail, upright
from .phone import ADDRESS, Phone, PhoneError
from .platforms import DRIVERS
from .platforms.base import DriverError
from .publisher import SETTINGS, Publisher, send_notification
from .vault import Sessions, Vault, check_password, hash_password

LOG = logging.getLogger("castwerk")
COOKIE = "castwerk_session"
# Restoring looks after itself: on a fresh installation nobody can be signed in, see backup.py.
OPEN_PATHS = {"/api/state", "/api/setup", "/api/login", "/api/health", "/api/restore", "/api/restore/now"}
COLOR = r"^#[0-9a-fA-F]{6}$"


# ---------------------------------------------------------------- request bodies

# Every text has a limit, also because pydantic only looks for broken Unicode where it has something to check.
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Word = Annotated[str, Field(max_length=100)]


def _web_address(value: str | None) -> str | None:
    if value and not re.fullmatch(r"https?://\S+", value):
        raise ValueError("the link has to start with https://")
    return value


Link = Annotated[str, Field(max_length=2000), AfterValidator(_web_address)]
Secrets = dict[Word, Annotated[str, Field(max_length=10_000)]]


class KnownOptions(BaseModel):
    """The options the core reads itself. All others belong to the drivers and pass through as they are."""

    model_config = ConfigDict(strict=True)
    text: str | None = Field(default=None, max_length=60_000)
    title: str | None = Field(default=None, max_length=300)
    link: Link | None = None
    media: list[int] | None = Field(default=None, max_length=50)
    alt: dict[str, str] | None = None
    answers: Annotated[list[Annotated[str, Field(max_length=1000)]], Field(max_length=50)] | Annotated[str, Field(max_length=10_000)] | None = None
    fit: Literal["", "auto", "blur", "crop", "none"] | None = None
    mode: Literal["", "auto", "assist"] | None = None
    daily_limit: Annotated[int, Field(ge=0, le=1000)] | Literal[""] | None = None
    min_gap_minutes: Annotated[int, Field(ge=0, le=10_080)] | Literal[""] | None = None
    max_text: Annotated[str, Field(max_length=6, pattern=r"^[\x20-\x7e]*$")] | int | None = None
    phone: Annotated[str, Field(pattern=ADDRESS.pattern)] | Literal[""] | None = None


def _storable(options: dict) -> dict:
    json.dumps(options, ensure_ascii=False, allow_nan=False).encode()  # NaN or half an emoji would break every later answer
    KnownOptions.model_validate(options)
    return options


def _lines(value: Any) -> Any:
    """Windows ends a line with two characters. Most editors would make two lines of them."""
    if isinstance(value, dict):
        return {key: _lines(part) for key, part in value.items()}
    return value.replace("\r\n", "\n").replace("\r", "\n") if isinstance(value, str) else value


def _being_typed(options: dict) -> dict:
    """While somebody types a link, it is not one yet. The check says so next to the account instead of refusing everything."""
    link = options.get("link")
    _storable({**options, "link": None} if isinstance(link, str) and len(link) <= 5000 else options)
    return options


Text = Annotated[str, AfterValidator(_lines)]
Options = Annotated[dict[str, Any], AfterValidator(_storable), AfterValidator(_lines)]


class Password(BaseModel):
    password: str = Field(min_length=1, max_length=500)


class FirstPassword(Password):
    timezone: str = Field(default="", max_length=100)  # that of the browser


class NewPassword(BaseModel):
    current: str = Field(max_length=500)
    password: str = Field(min_length=10, max_length=500)


class BrandBody(BaseModel):
    name: Name
    color: str = Field(default="#ff6a3d", pattern=COLOR)


class AccountBody(BaseModel):
    brand_id: int
    platform: Word
    label: Name
    options: Options = {}
    secrets: Secrets = {}


class AccountPatch(BaseModel):
    label: Name | None = None
    brand_id: int | None = None
    options: Options | None = None
    secrets: Secrets | None = None


class TargetBody(BaseModel):
    account_id: int
    post_type: Word
    options: Options = {}


class CheckTarget(TargetBody):
    options: Annotated[dict[str, Any], AfterValidator(_being_typed), AfterValidator(_lines)] = {}


class PostBody(BaseModel):
    brand_id: int | None = None  # empty: the brand of the first account
    title: str = Field(default="", max_length=300)
    text: Text = Field(default="", max_length=60_000)
    link: Link = ""
    media: list[int] = Field(default=[], max_length=50)
    targets: list[TargetBody] = Field(default=[], max_length=100)
    action: Literal["draft", "schedule", "queue", "now", "live"] = "draft"
    on_live: Literal["", "once", "always"] = ""  # for “live”: only the next stream, or every one. A draft keeps the choice
    scheduled_at: Word | None = None
    timezone: Word | None = None
    repeat: Literal["", "daily", "weekdays", "weekly", "biweekly", "monthly"] = ""
    repeat_until: Word | None = None
    base: Word | None = None  # the updated_at these changes were made to


class CheckBody(BaseModel):
    text: Text = Field(default="", max_length=200_000)
    title: str = Field(default="", max_length=5000)
    link: str = Field(default="", max_length=5000)
    media: list[int] = Field(default=[], max_length=500)
    targets: list[CheckTarget] = Field(default=[], max_length=100)
    action: Literal["draft", "schedule", "queue", "now", "live"] = "draft"  # what the user is about to do with it


class KeyBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class MoveBody(BaseModel):
    scheduled_at: Word


class ConfirmBody(BaseModel):
    posted: bool
    url: Link = ""


class SlotsBody(BaseModel):
    slots: list[dict[str, Any]] = Field(max_length=200)


class SnippetBody(BaseModel):
    brand_id: int
    name: Name
    text: Text = Field(max_length=5000)


class SettingsBody(BaseModel):
    grace_minutes: int | None = Field(default=None, ge=1, le=10_080)
    timezone: Word | None = None
    notify_url: Link | None = None
    notify_on: Literal["problems", "all", "never"] | None = None
    cache_gb: int | None = Field(default=None, ge=1, le=1000)
    pause: bool | None = None
    language: Literal["", *CODES] | None = None  # empty: that of the browser
    checkup: Literal["never", "weekly"] | None = None
    checkup_day: int | None = Field(default=None, ge=0, le=6)
    checkup_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class PhoneBody(BaseModel):
    address: str = Field(max_length=200)
    pair_address: str = Field(default="", max_length=200)
    code: str = Field(default="", max_length=12, pattern=r"^\d*$")


class TouchBody(BaseModel):
    kind: Literal["tap", "swipe", "text", "key"]
    x: float = Field(default=0, ge=0, le=1)
    y: float = Field(default=0, ge=0, le=1)
    x2: float = Field(default=0, ge=0, le=1)
    y2: float = Field(default=0, ge=0, le=1)
    text: str = Field(default="", max_length=2000)


# ---------------------------------------------------------------- application


class BodyLimit:
    """Only uploads may be large. Everything else is read into memory, for the sign-in even before the password is known."""

    def __init__(self, app, limit: int = 8 * MB) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope["path"] in ("/api/media", "/api/restore"):
            await self.app(scope, receive, send)
            return
        received = 0

        async def counted():
            nonlocal received
            message = await receive()
            received += len(message.get("body") or b"")
            if received > self.limit:
                raise HTTPException(413, "this is too much text")
            return message

        await self.app(scope, counted, send)


def _local_name(host: str) -> bool:
    """An address or a name that only exists in the own network, so no website can own it."""
    name = re.sub(r":\d+$", "", host.lower()).strip("[]").rstrip(".")
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return bool(name) and ("." not in name or name.endswith((".localhost", ".local", ".lan", ".internal", ".home.arpa")))


def create_app(config: Config | None = None) -> FastAPI:
    config = config or Config()
    backup.finish_restore(config)  # before anything opens the database
    db = Database(config.db_path)
    bus, vault, sessions = Bus(), Vault(config.data_dir), Sessions(db)
    keys = ApiKeys(db)
    browsers, pipeline = Browsers(config), Pipeline(config)
    phone = Phone(config, db)
    drawing = asyncio.Semaphore(2)  # thumbnails at the same time
    publisher = Publisher(config, db, bus, vault, browsers, pipeline, phone)
    checks = checkup.Checkup(publisher)
    watcher = live.Watcher(db, bus, vault, publisher)

    if config.password:
        stored = db.setting("password")
        if not stored or not check_password(config.password, stored):
            db.set_setting("password", hash_password(config.password))
            sessions.revoke_all()
            keys.revoke_all()  # whoever knew the old password may have made one
    if not db.one("SELECT id FROM brands LIMIT 1"):
        db.insert("brands", name="My brand", created_at=clock.iso(clock.now()))
    if db.setting("installation") is None:
        db.set_setting("installation", secrets.token_hex(8))

    async def housekeeping() -> None:
        while True:
            await asyncio.sleep(60)
            try:
                if await browsers.sweep():
                    bus.send("accounts")
                await asyncio.to_thread(pipeline.prune, db.setting("cache_gb", SETTINGS["cache_gb"]) * 1024 * MB)
                await asyncio.to_thread(_prune_shots, config, db)
            except Exception:
                LOG.exception("housekeeping failed")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Two servers on one data directory (an update while the old container still runs) would post everything twice.
        with (config.run_dir / "lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError(f"another Castwerk is already running with {config.data_dir}") from error
            except OSError:
                LOG.warning("this file system has no locks: make sure that only one Castwerk uses %s", config.data_dir)
            for leftover in (*config.media_dir.glob("part-*"), *config.cache_dir.glob("*.part.*")):
                leftover.unlink(missing_ok=True)
            async with serving():
                yield

    @asynccontextmanager
    async def serving():
        tasks = [asyncio.create_task(job) for job in (publisher.run(), housekeeping(), checks.run(), watcher.run())]
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await publisher.stop()
        await browsers.stop_all()
        db.close()

    app = FastAPI(title="Castwerk", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.publisher, app.state.browsers, app.state.vault = db, publisher, browsers, vault

    # ------------------------------------------------------------ access control

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, error: RequestValidationError):
        # The standard answer repeats the input, which may be a password or a number that JSON cannot hold.
        problems = [f"{'.'.join(str(part) for part in problem['loc'][1:])}: {problem['msg'].removeprefix('Value error, ')}" for problem in error.errors()]
        return JSONResponse({"detail": tr("\n".join(problems[:5]))}, 422)

    @app.exception_handler(OverflowError)
    async def too_big(_request: Request, _error: OverflowError):
        return JSONResponse({"detail": tr("a number is out of range")}, 422)

    @app.exception_handler(HTTPException)
    async def refused(_request: Request, error: HTTPException):
        return JSONResponse({"detail": tr(error.detail) if isinstance(error.detail, str) else error.detail}, error.status_code, headers=error.headers)

    app.add_middleware(BodyLimit)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.scope["path"]  # the one the router uses, unlike a URL that is put together from headers
        wanted = request.headers.get(HEADER, "")
        current_language.set(wanted if wanted in CODES else "en")
        if path.startswith("/api/"):
            key = bearer(request.headers.get("authorization"))
            if key is not None:  # a script: browsers never add this header by themselves
                if (scope := keys.scope(key)) is None:
                    return JSONResponse({"detail": tr("this API key is not valid")}, 401)
                if path not in OPEN_PATHS and not key_allowed(request.method, path, scope):
                    return JSONResponse({"detail": tr("an API key cannot do this, use the web interface")}, 403)
                request.state.scope = scope
            elif request.method not in ("GET", "HEAD") and request.headers.get("x-castwerk") != "1":
                # A foreign website cannot send this header, so it cannot act in the user's name.
                return JSONResponse({"detail": "missing X-Castwerk header"}, 403)
            elif path not in OPEN_PATHS and not sessions.valid(request.cookies.get(COOKIE)):
                return JSONResponse({"detail": tr("please sign in")}, 401)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline';"
            " connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        return response

    def client(request: Request) -> str:
        """Who is asking, for the limit on wrong passwords. Behind a reverse proxy every request comes from the proxy, and
        a stranger with wrong passwords would lock out everybody. The last address in the header is the one the proxy added."""
        if config.secure_cookie and (forwarded := ",".join(request.headers.getlist("x-forwarded-for")).split(",")[-1].strip()):
            return forwarded[:60]
        return request.client.host if request.client else "?"

    def set_cookie(response: Response) -> None:
        response.set_cookie(COOKIE, sessions.create(), max_age=30 * 86400, httponly=True, samesite="strict", secure=config.secure_cookie, path="/")

    def first_zone(name: str) -> None:
        """Until somebody chooses a time zone, the one of the first visitor is the best guess."""
        if db.setting("timezone") is None and name:
            try:
                clock.zone(name)
                db.set_setting("timezone", name)
            except ValueError:
                pass

    @app.get("/api/health")
    def health():
        db.one("SELECT 1 AS ok")
        if time.monotonic() - publisher.beat > 120:  # Docker shows the container as unhealthy, instead of posts that silently stay behind
            raise HTTPException(503, "the scheduler has stopped, restart Castwerk")
        return {"ok": True}

    @app.get("/api/state")
    def state(request: Request):
        signed_in = sessions.valid(request.cookies.get(COOKIE))
        answer: dict[str, Any] = {"setup": db.setting("password") is None, "signed_in": signed_in, "language": db.setting("language", SETTINGS["language"])}
        if signed_in:
            answer |= {
                "version": __version__, "browser": browsers.available(), "sandbox": browsers.sandboxed,
                "ffmpeg": bool(shutil.which("ffmpeg")), "adb": bool(shutil.which(config.adb)),
                "pause": db.setting("pause", False), "timezone": db.setting("timezone", SETTINGS["timezone"]),
                "installation": db.setting("installation"),  # changes with every restore: the same numbers mean other posts and files then
            }
        return answer

    @app.post("/api/setup")
    def setup(body: FirstPassword, request: Request, response: Response):
        if not _local_name(request.headers.get("host", "")):
            # A website can let its own name point to this computer. Before there is a password, nothing else would stop it.
            raise HTTPException(403, "to choose the first password, open Castwerk with localhost or its IP address, or set CASTWERK_PASSWORD")
        if len(body.password) < 10:
            raise HTTPException(422, "use at least 10 characters")
        with db.transaction():
            if db.setting("password") is not None:
                raise HTTPException(409, "a password is already set")
            db.set_setting("password", hash_password(body.password))
        first_zone(body.timezone)
        db.set_setting("seen_language", current_language.get())
        db.run("UPDATE brands SET name=? WHERE name='My brand'", tr("My brand"))
        set_cookie(response)
        return {"ok": True}

    @app.post("/api/login")
    def login(body: FirstPassword, request: Request, response: Response):
        who = client(request)
        if not sessions.attempt(who):
            raise HTTPException(429, "too many attempts, wait five minutes")
        stored = db.setting("password")
        if not stored or not check_password(body.password, stored):
            raise HTTPException(401, "wrong password")
        sessions.succeeded(who)
        first_zone(body.timezone)
        db.set_setting("seen_language", current_language.get())  # for messages, as long as nobody has chosen one
        set_cookie(response)
        return {"ok": True}

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        sessions.revoke(request.cookies.get(COOKIE, ""))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.post("/api/password")
    def change_password(body: NewPassword, request: Request, response: Response):
        who = client(request)
        if config.password:
            raise HTTPException(409, "the password is set by CASTWERK_PASSWORD, change it there")
        if not sessions.attempt(who):
            raise HTTPException(429, "too many attempts, wait five minutes")
        if not check_password(body.current, db.setting("password")):
            raise HTTPException(403, "the current password is wrong")
        sessions.succeeded(who)
        db.set_setting("password", hash_password(body.password))
        sessions.revoke_all()
        set_cookie(response)
        return {"ok": True}

    @app.get("/api/keys")
    def list_keys():
        return keys.all()

    @app.post("/api/keys")
    def add_key(body: KeyBody):
        key_id, token = keys.create(body.name.strip())
        bus.send("keys")
        return {"id": key_id, "key": token}

    @app.delete("/api/keys/{key_id}")
    def delete_key(key_id: int):
        keys.revoke(key_id)
        bus.send("keys")
        return {"ok": True}

    # ------------------------------------------------------------ catalogue and settings

    @app.get("/api/platforms")
    def platforms():
        return [_translated(driver.platform.public()) for driver in DRIVERS.values()]

    @app.get("/api/settings")
    def get_settings():
        return {key: db.setting(key, default) for key, default in SETTINGS.items()}

    @app.put("/api/settings")
    def put_settings(body: SettingsBody):
        values = body.model_dump(exclude_none=True)
        if "timezone" in values:
            _zone(values["timezone"])
        for key, value in values.items():
            db.set_setting(key, value)
        if body.pause is False:
            db.run("DELETE FROM settings WHERE key='restored'")  # whoever ends the pause has dealt with the note about it, see backup.py
        checks.plan()
        bus.send("settings")
        publisher.wake()
        return get_settings()

    @app.post("/api/settings/test-notification")
    async def test_notification():
        address = db.setting("notify_url", "")
        if not address:
            raise HTTPException(409, "enter an address first")
        if problem := await send_notification(address, tr("Castwerk can reach you. 🎉", publisher.language())):
            raise HTTPException(502, problem)
        return {"ok": True}

    # ------------------------------------------------------------ brands, slots, snippets

    def need(table: str, row_id: int) -> dict:
        row = db.one(f"SELECT * FROM {table} WHERE id=?", row_id)
        if row is None:
            raise HTTPException(404, "not found")
        return row

    @app.get("/api/brands")
    def list_brands():
        brands = db.all("SELECT * FROM brands ORDER BY id")
        for brand in brands:
            brand["slots"] = db.all("SELECT weekday, time FROM slots WHERE brand_id=? ORDER BY weekday, time", brand["id"])
            brand["snippets"] = db.all("SELECT id, name, text FROM snippets WHERE brand_id=? ORDER BY name", brand["id"])
        return brands

    @app.post("/api/brands")
    def add_brand(body: BrandBody):
        brand_id = db.insert("brands", name=body.name, color=body.color, created_at=clock.iso(clock.now()))
        bus.send("brands")
        return need("brands", brand_id)

    @app.put("/api/brands/{brand_id}")
    def edit_brand(brand_id: int, body: BrandBody):
        need("brands", brand_id)
        db.update("brands", brand_id, name=body.name, color=body.color)
        bus.send("brands")
        return need("brands", brand_id)

    @app.delete("/api/brands/{brand_id}")
    def delete_brand(brand_id: int):
        need("brands", brand_id)
        if db.one("SELECT COUNT(*) AS n FROM brands")["n"] == 1:
            raise HTTPException(409, "at least one brand has to stay")
        if db.one("SELECT id FROM accounts WHERE brand_id=? LIMIT 1", brand_id):
            raise HTTPException(409, "remove or move the accounts of this brand first")
        with db.transaction():  # an account that moved to another brand can still have posts here
            if db.one("SELECT t.id FROM targets t JOIN posts p ON p.id=t.post_id WHERE p.brand_id=? AND t.status IN ('queued','running','waiting')", brand_id):
                raise HTTPException(409, "this brand still has planned posts")
            db.run("DELETE FROM brands WHERE id=?", brand_id)
        bus.send("brands")
        return {"ok": True}

    @app.put("/api/brands/{brand_id}/slots")
    def put_slots(brand_id: int, body: SlotsBody):
        need("brands", brand_id)
        wanted = set()
        for slot in body.slots:
            if slot.get("weekday") not in range(7) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(slot.get("time", ""))):
                raise HTTPException(422, "a slot needs a weekday (0-6) and a time (HH:MM)")
            wanted.add((slot["weekday"], slot["time"]))
        with db.transaction():
            db.run("DELETE FROM slots WHERE brand_id=?", brand_id)
            for weekday, at in sorted(wanted):
                db.insert("slots", brand_id=brand_id, weekday=weekday, time=at)
        bus.send("brands")
        return {"ok": True}

    @app.post("/api/snippets")
    def add_snippet(body: SnippetBody):
        need("brands", body.brand_id)
        snippet_id = db.insert("snippets", **body.model_dump())
        bus.send("brands")
        return need("snippets", snippet_id)

    @app.delete("/api/snippets/{snippet_id}")
    def delete_snippet(snippet_id: int):
        db.run("DELETE FROM snippets WHERE id=?", snippet_id)
        bus.send("brands")
        return {"ok": True}

    # ------------------------------------------------------------ accounts

    def show_account(account: dict) -> dict:
        shown = {key: value for key, value in account.items() if key != "secrets"}
        shown["has_secrets"] = bool(account["secrets"])
        session = browsers.sessions.get(account["id"])
        shown["checking"] = checks.uses(account["id"])
        shown["window"] = bool(session and session.alive) and not shown["checking"]
        shown["busy"] = account["id"] in publisher._busy_accounts
        shown["status_note"] = tr(account["status_note"])
        return shown

    def driver_of(account: dict):
        driver = DRIVERS.get(account["platform"])
        if driver is None:
            raise HTTPException(409, "this platform is not supported any more")
        return driver

    async def verify(account: dict) -> dict:
        """Test the stored credentials or the browser sign-in and remember the outcome."""
        driver = driver_of(account)
        status, note, handle = account["status"], "", account["handle"]
        try:
            if driver.verify:
                handle = await driver.verify(vault.open(account["secrets"]), account["options"])
                status = "connected"
            elif driver.platform.method == "phone":
                await phone.of(account["id"]).connect()
                status = "connected"
            else:
                status = "connected" if browsers.signed_in(account["id"], driver.platform.login_cookies) else "needs_login"
        except (DriverError, PhoneError, ValueError) as error:
            # A platform that does not answer says nothing about the sign-in.
            status, note = "connected" if status == "connected" and getattr(error, "retry", False) else "needs_login", str(error)
        except Exception as error:
            LOG.exception("the account %s could not be checked", account["id"])
            note = f"could not be checked ({type(error).__name__})"
        db.update("accounts", account["id"], status=status, status_note=note, handle=handle or "", checked_at=clock.iso(clock.now()))
        bus.send("accounts")
        return show_account(need("accounts", account["id"]))

    @app.get("/api/accounts")
    def list_accounts():
        return [show_account(account) for account in db.all("SELECT * FROM accounts ORDER BY brand_id, platform, label")]

    @app.post("/api/accounts")
    async def add_account(body: AccountBody):
        need("brands", body.brand_id)
        if body.platform not in DRIVERS:
            raise HTTPException(422, "unknown platform")
        platform = DRIVERS[body.platform].platform
        missing = [o.label for o in platform.credentials if o.required and not body.secrets.get(o.key, "").strip()]
        if missing:
            raise HTTPException(422, f"missing: {', '.join(missing)}")
        account_id = db.insert(
            "accounts", brand_id=body.brand_id, platform=body.platform, label=body.label, options=body.options,
            secrets=vault.seal({k: v.strip() for k, v in body.secrets.items() if v.strip()}), created_at=clock.iso(clock.now()),
        )
        # A profile folder left over from an earlier account with this number must never be reused.
        await asyncio.to_thread(shutil.rmtree, browsers.profile(account_id), True)
        account = need("accounts", account_id)
        if DRIVERS[body.platform].verify:
            return await verify(account)
        bus.send("accounts")
        return show_account(account)

    @app.patch("/api/accounts/{account_id}")
    async def edit_account(account_id: int, body: AccountPatch):
        account = need("accounts", account_id)
        values = body.model_dump(exclude_none=True, exclude={"secrets"})
        if "brand_id" in values:
            need("brands", values["brand_id"])
        changed = {k: v.strip() for k, v in (body.secrets or {}).items() if v.strip()}
        if changed:
            try:
                current = vault.open(account["secrets"])
            except ValueError:
                current = {}
            values["secrets"] = vault.seal({**current, **changed})
        db.update("accounts", account_id, **values)
        bus.send("accounts")
        account = need("accounts", account_id)
        return await verify(account) if changed and driver_of(account).verify else show_account(account)

    @app.delete("/api/accounts/{account_id}")
    async def delete_account(account_id: int):
        need("accounts", account_id)
        if account_id in publisher._busy_accounts:
            raise HTTPException(409, "this account is in use right now")
        db.run("DELETE FROM accounts WHERE id=?", account_id)
        await browsers.forget(account_id)
        bus.send("accounts")
        bus.send("posts")
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/check")
    async def check_account(account_id: int, signed_in: bool = False):
        account = need("accounts", account_id)
        if signed_in and driver_of(account).platform.method == "browser":
            # The check knows a session by the name of its cookie. When a site renames it, the user knows better.
            db.update("accounts", account_id, status="connected", status_note="", checked_at=clock.iso(clock.now()))
            bus.send("accounts")
            return show_account(need("accounts", account_id))
        shown = await verify(account)
        return shown

    @app.post("/api/accounts/{account_id}/window")
    async def open_window(account_id: int):
        account = need("accounts", account_id)
        platform = driver_of(account).platform
        if not platform.login_url:
            raise HTTPException(409, "this platform needs no browser")
        try:
            async with publisher.for_the_user(account_id):
                await browsers.open_for_human(account_id, platform.login_url)
        except BrowserBusy as error:
            raise HTTPException(409, str(error)) from error
        except BrowserError as error:
            raise HTTPException(503, str(error)) from error
        bus.send("accounts")
        return show_account(account)

    @app.delete("/api/accounts/{account_id}/window")
    async def close_window(account_id: int):
        account = need("accounts", account_id)
        if browsers.lock(account_id).locked():
            raise HTTPException(409, "this account is in use right now")
        await browsers.stop(account_id)  # closing also makes Chromium write its cookies to disk
        return await verify(account)

    @app.websocket("/api/accounts/{account_id}/screen")
    async def screen(socket: WebSocket, account_id: int):
        origin, token = urlsplit(socket.headers.get("origin", "")).netloc, socket.cookies.get(COOKIE)
        if not sessions.valid(token) or origin != socket.headers.get("host"):
            await socket.close(4401, "please sign in")
            return
        if checks.uses(account_id):
            await socket.close(4409, "this account is being checked")  # a press on Post would publish the sample
            return
        await desktop.bridge(socket, browsers, account_id, lambda: sessions.valid(token))

    # ------------------------------------------------------------ phone

    # ``account`` picks the phone of this account, 0 is the one from the settings.
    @app.get("/api/phone")
    async def phone_state(account: int = 0):
        return await phone.of(account).state()

    @app.put("/api/phone")
    async def phone_connect(body: PhoneBody, account: int = 0):
        if account:
            need("accounts", account)
        try:
            return await phone.of(account).setup(body.address, body.pair_address, body.code)
        except PhoneError as error:
            raise HTTPException(502, str(error)) from error

    def nobody_checks(account: int) -> None:
        if checks.uses_phone(phone.of(account).address):  # a tap on the last button would publish the sample
            raise HTTPException(409, "the check-up uses this phone right now")

    @app.get("/api/phone/screen")
    async def phone_screen(account: int = 0):
        nobody_checks(account)
        try:
            return Response(await phone.of(account).picture(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
        except PhoneError as error:
            raise HTTPException(502, str(error)) from error

    @app.post("/api/phone/touch")
    async def phone_touch(body: TouchBody, account: int = 0):
        nobody_checks(account)
        try:
            await phone.of(account).touch(body.kind, body.x, body.y, body.x2, body.y2, body.text)
        except PhoneError as error:
            raise HTTPException(502, str(error)) from error
        return {"ok": True}

    # ------------------------------------------------------------ media

    def show_media(item: dict) -> dict:
        return {key: value for key, value in item.items() if key not in ("file", "sha256")}

    @app.get("/api/media")
    def list_media(limit: int = 200, before: int = 0, ids: str = ""):
        if ids:  # the files of one post, however old they are
            wanted = [int(number) for number in ids.split(",")[:100] if number.isdecimal() and len(number) < 16]
            return [show_media(item) for item in db.all(f"SELECT * FROM media WHERE id IN ({','.join('?' * len(wanted))})", *wanted)]
        rows = db.all(
            "SELECT * FROM media WHERE (?=0 OR id < ?) ORDER BY id DESC LIMIT ?", before, before, min(max(limit, 1), 500)
        )
        return [show_media(item) for item in rows]

    @app.post("/api/media")
    async def add_media(request: Request, name: str):
        """The request body is the file itself, so it goes to disk once and never through memory as a whole."""
        name = Path(name.replace("\\", "/")).name or "file"
        suffix = Path(name).suffix.lower()
        name = f"{Path(name).stem[:190]}{suffix}" if len(name) > 200 else name
        if suffix not in MIMES and suffix not in PHOTO_TYPES:
            raise HTTPException(415, "use JPG, PNG, WebP, HEIC, AVIF, GIF, MP4, MOV, WebM, MKV or PDF files")
        token = secrets.token_hex(16)
        target = config.media_dir / f"part-{token}{suffix}"  # a leftover of a crash is deleted at the next start
        digest, size = hashlib.sha256(), 0
        try:
            with target.open("wb") as out:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > config.max_upload_mb * MB:
                        raise HTTPException(413, f"files may have up to {config.max_upload_mb} MB")
                    digest.update(chunk)
                    await asyncio.to_thread(out.write, chunk)
            if not size:
                raise MediaError("the file is empty")
            if suffix in PHOTO_TYPES:
                photo, target = target, target.with_suffix(".jpg")
                try:
                    await asyncio.to_thread(photo_to_jpeg, photo, target)
                finally:
                    photo.unlink(missing_ok=True)
            if suffix in PHOTO_TYPES or suffix != ".gif" and suffix in IMAGE_TYPES and await asyncio.to_thread(upright, target):
                size, digest = target.stat().st_size, hashlib.sha256(await asyncio.to_thread(target.read_bytes))
            info = await probe(target)
            target = target.rename(config.media_dir / f"{token}{info['suffix']}")
            media_id = db.insert(
                "media", name=name, file=target.name, kind=info["kind"], mime=MIMES[target.suffix], pages=info.get("pages", 0),
                width=info["width"], height=info["height"], duration=info["duration"], size=size, sha256=digest.hexdigest(),
                has_audio=int(info["has_audio"]), created_at=clock.iso(clock.now()),
            )
        except MediaError as error:
            target.unlink(missing_ok=True)
            raise HTTPException(422, f"{name}: {error}") from error
        except OSError as error:
            target.unlink(missing_ok=True)
            raise HTTPException(507, f"{name} could not be saved: {error.strerror}") from error
        except ClientDisconnect:
            target.unlink(missing_ok=True)
            return Response(status_code=400)  # the upload was stopped, nobody reads this
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        bus.send("media")
        return show_media(need("media", media_id))

    @app.get("/api/media/{media_id}/file")
    def media_file(media_id: int):
        item = need("media", media_id)
        return FileResponse(config.media_dir / item["file"], media_type=item["mime"], headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/media/{media_id}/thumb")
    async def media_thumb(media_id: int):
        item = need("media", media_id)
        path = config.cache_dir / f"thumb-{Path(item['file']).stem}.jpg"
        if not path.exists():
            try:
                async with drawing:
                    await thumbnail(config.media_dir / item["file"], path, item["kind"], item["duration"])
            except MediaError as error:
                raise HTTPException(422, str(error)) from error
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @app.put("/api/media/{media_id}/design")
    def put_design(media_id: int, design: dict[str, Any]):
        """What the picture editor made this picture from. Castwerk only keeps it, the editor in the browser reads it."""
        item = need("media", media_id)
        version = design.get("version")
        if type(version) is not int or version < 1:
            raise HTTPException(422, "this is not a design of the picture editor")
        try:
            text = json.dumps(design, ensure_ascii=False, allow_nan=False)
            size = len(text.encode())
        except (ValueError, RecursionError) as error:  # NaN or half an emoji would break every later answer
            raise HTTPException(422, "this design holds characters that cannot be saved") from error
        if size > 20_000:
            raise HTTPException(413, "this design is too large, use shorter texts")
        if item["kind"] != "image":
            raise HTTPException(409, "only a picture can have a design")
        db.update("media", media_id, design=text)
        bus.send("media")
        return show_media(need("media", media_id))

    @app.delete("/api/media/{media_id}")
    def delete_media(media_id: int):
        item = need("media", media_id)
        for post in db.all(
            "SELECT DISTINCT p.id, p.media FROM posts p JOIN targets t ON t.post_id=p.id WHERE t.status IN ('queued','running','waiting')"
            " OR p.status='scheduled' AND p.repeat<>'' AND p.repeated=0"  # this one was skipped, but the series goes on
            " OR p.status='live'"
        ):
            overrides = db.all("SELECT options FROM targets WHERE post_id=?", post["id"])
            if media_id in post["media"] or any(media_id in (row["options"].get("media") or []) for row in overrides):
                raise HTTPException(409, "a planned post still uses this file")
        db.run("DELETE FROM media WHERE id=?", media_id)
        (config.media_dir / item["file"]).unlink(missing_ok=True)
        (config.cache_dir / f"thumb-{Path(item['file']).stem}.jpg").unlink(missing_ok=True)
        bus.send("media")
        return {"ok": True}

    # ------------------------------------------------------------ posts

    def show_posts(where: str, *args: Any) -> list[dict]:
        posts = db.all(f"SELECT * FROM posts WHERE {where}", *args)
        if not posts:
            return []
        marks = ",".join("?" * len(posts))
        grouped: dict[int, list[dict]] = {post["id"]: [] for post in posts}
        for target in db.all(f"SELECT * FROM targets WHERE post_id IN ({marks}) ORDER BY id", *grouped):
            grouped[target["post_id"]].append({**target, "error": tr(target["error"]), "hint": tr(target["hint"])})
        for post in posts:
            post["targets"] = grouped[post["id"]]
            post["state"] = _post_state(post["status"], [target["status"] for target in post["targets"]])
        return posts

    def show_post(post_id: int) -> dict:
        posts = show_posts("id=?", post_id)
        if not posts:
            raise HTTPException(404, "not found")
        return posts[0]

    @app.get("/api/posts")
    def list_posts(start: str = "", end: str = "", status: str = "", limit: int = 0):
        where, args = ["1=1"], []
        tz = db.setting("timezone", SETTINGS["timezone"])
        for bound, sign in ((start, ">="), (end, "<")):
            if bound:
                where.append(f"scheduled_at {sign} ?")
                args.append(clock.iso(_time(bound, tz)))
        status = "scheduled" if status == "queued" else status  # the word for a single account
        if status and status not in STATES:
            raise HTTPException(422, f"unknown status, use one of: {', '.join(STATES)}")
        everything_open = not limit and not status
        limit = min(max(limit or 500, 1), 2000)
        order = "ORDER BY COALESCE(scheduled_at, updated_at) DESC, id DESC LIMIT ?"
        # The state of a post follows from those of its accounts, so it is only known after reading them.
        if not everything_open:
            return [post for post in show_posts(f"{' AND '.join(where)} {order}", *args, 20_000 if status else limit) if not status or post["state"] == status][:limit]
        # What is not over yet always comes along: posts planned far ahead must not hide what needs somebody today.
        is_open = "(status='draft' OR id IN (SELECT post_id FROM targets WHERE status NOT IN ('done','cancelled')))"
        found = ' AND '.join(where)
        return show_posts(f"{found} AND ({is_open} OR id IN (SELECT id FROM posts WHERE {found} AND NOT {is_open} {order})) {order}", *args, *args, limit, 20_000)

    @app.get("/api/posts/{post_id}")
    def get_post(post_id: int):
        return show_post(post_id)

    def checked(body: PostBody | CheckBody, target: TargetBody, account: dict) -> dict:
        post, options = body.model_dump(), target.options
        if body.action == "live":  # checked with an example, a real title that is longer is cut
            post, options = live.filled(post, options, live.SAMPLE)
        found = check_target(db, post, account, target.post_type, options)
        if body.action in ("schedule", "queue", "now"):
            driver = DRIVERS.get(account["platform"])
            kind = driver.platform.type(target.post_type) if driver else None
            found["notes"] += live.left_open(post, options, bool(kind) and (kind.needs_title or any(option.key == "title" for option in kind.options)))
        return found

    @app.post("/api/check")
    def check_post(body: CheckBody):
        """Live check for the editor."""
        results = []
        for target in body.targets:
            account = need("accounts", target.account_id)
            found = checked(body, target, account)
            results.append({"account_id": target.account_id, "post_type": target.post_type, **{key: list(map(tr, texts)) for key, texts in found.items()}})
        return results

    def plan(body: PostBody, post_id: int | None, request_key: str | None = None) -> dict:
        if body.brand_id is None:
            body.brand_id = need("accounts", body.targets[0].account_id)["brand_id"] if body.targets else db.one("SELECT MIN(id) AS id FROM brands")["id"]
        need("brands", body.brand_id)
        tz = body.timezone or db.setting("timezone", SETTINGS["timezone"])
        _zone(tz)
        now = clock.now()
        due = None
        if body.action == "schedule":
            if not body.scheduled_at:
                raise HTTPException(422, "choose a date and time")
            due = _time(body.scheduled_at, tz)
            if due < now - timedelta(minutes=2):
                raise HTTPException(422, "this time is in the past")
        elif body.action == "now":
            due = now
        elif body.action == "draft" and body.scheduled_at:
            due = _time(body.scheduled_at, tz)
        elif body.action == "queue":
            slots = db.all("SELECT weekday, time FROM slots WHERE brand_id=?", body.brand_id)
            planned = db.all("SELECT scheduled_at FROM posts WHERE brand_id=? AND status='scheduled' AND id<>?", body.brand_id, post_id or 0)
            due = clock.next_slot(slots, tz, now, {row["scheduled_at"] for row in planned})
            if due is None:
                raise HTTPException(409, "this brand has no posting times yet, add some in the settings")
        if body.action != "draft":
            if not body.targets:
                raise HTTPException(422, "choose at least one account")
            problems = []
            for target in body.targets:
                account = need("accounts", target.account_id)
                problems += [f"{account['label']}: {problem}" for problem in checked(body, target, account)["errors"]]
            if problems:
                raise HTTPException(422, "\n".join(problems))
        seen = set()
        for target in body.targets:
            need("accounts", target.account_id)
            if (target.account_id, target.post_type) in seen:
                raise HTTPException(422, "the same account and post type is selected twice")
            seen.add((target.account_id, target.post_type))
        values = {
            "brand_id": body.brand_id, "title": body.title.strip(), "text": body.text, "link": body.link, "media": body.media,
            "status": body.action if body.action in ("draft", "live") else "scheduled", "scheduled_at": clock.iso(due) if due else None,
            "on_live": body.on_live or "always" if body.action == "live" else body.on_live if body.action == "draft" else "", "timezone": tz,
            "valid_until": "",
            "repeat": "" if body.action == "live" else body.repeat, **_rhythm(due, tz, body.repeat, None),
            "repeat_until": clock.iso(_time(body.repeat_until, tz)) if body.repeat_until else None,
            "repeated": 0, "updated_at": clock.iso(now),
        }
        with db.transaction():
            if post_id is None:
                post_id = db.insert("posts", **values, created_at=clock.iso(now), request_key=request_key)
            else:
                before = need("posts", post_id)
                if body.base and body.base != before["updated_at"]:
                    raise HTTPException(409, "this post was changed somewhere else in the meantime")
                values["updated_at"] = _changed(before)
                values["repeated"] = before["repeated"]  # its follow-up exists already, a second one would post twice
                values |= _rhythm(due, tz, body.repeat, before)
                states = [row["status"] for row in db.all("SELECT status FROM targets WHERE post_id=?", post_id)]
                if any(status in ("running", "done", "uncertain", "waiting") for status in states):
                    raise HTTPException(409, "this post is already on its way, duplicate it instead")
                db.update("posts", post_id, **values)
                db.run("DELETE FROM targets WHERE post_id=?", post_id)
            for target in body.targets:
                db.insert(
                    "targets", post_id=post_id, account_id=target.account_id, post_type=target.post_type, options=target.options,
                    status="draft" if body.action in ("draft", "live") else "queued", due_at=clock.iso(due) if due and body.action != "draft" else None,
                )
        bus.send("posts")
        publisher.wake()
        return show_post(post_id)

    @app.post("/api/posts")
    async def add_post(body: PostBody, request: Request):
        # A script that lost the answer can send the same request again without posting twice.
        request_key = request.headers.get("idempotency-key", "").strip()[:200] or None
        if request_key and (made := db.one("SELECT id FROM posts WHERE request_key=?", request_key)):
            return show_post(made["id"])
        return plan(body, None, request_key)

    @app.put("/api/posts/{post_id}")
    async def edit_post(post_id: int, body: PostBody):
        need("posts", post_id)
        return plan(body, post_id)

    @app.post("/api/posts/{post_id}/move")
    async def move_post(post_id: int, body: MoveBody):
        """Drag and drop in the calendar."""
        post = need("posts", post_id)
        if post["status"] == "live":
            raise HTTPException(409, "this post waits for your stream, edit it to give it a time instead")
        due = _time(body.scheduled_at, post["timezone"])
        if due < clock.now() - timedelta(minutes=2):
            raise HTTPException(422, "this time is in the past")
        with db.transaction():
            targets = db.all("SELECT * FROM targets WHERE post_id=?", post_id)
            if any(target["status"] not in ("draft", "queued", "missed", "failed", "cancelled") for target in targets):
                raise HTTPException(409, "this post is already on its way")
            db.update(
                "posts", post_id, scheduled_at=clock.iso(due), valid_until="", updated_at=_changed(post), **_rhythm(due, post["timezone"], post["repeat"], post),
            )
            for target in targets:
                if target["status"] in ("queued", "missed", "failed"):
                    db.update("targets", target["id"], status="queued", due_at=clock.iso(due), attempts=0, error="", hint="", finished_at=None)
        bus.send("posts")
        publisher.wake()
        return show_post(post_id)

    @app.post("/api/posts/{post_id}/duplicate")
    def duplicate_post(post_id: int):
        post = need("posts", post_id)
        stamp = clock.iso(clock.now())
        with db.transaction():
            copy = db.insert(
                "posts", brand_id=post["brand_id"], title=post["title"], text=post["text"], link=post["link"], media=post["media"],
                timezone=post["timezone"], on_live=post["on_live"], created_at=stamp, updated_at=stamp,
            )
            for target in db.all("SELECT * FROM targets WHERE post_id=? ORDER BY id", post_id):
                db.insert("targets", post_id=copy, account_id=target["account_id"], post_type=target["post_type"], options=target["options"])
        bus.send("posts")
        return show_post(copy)

    @app.delete("/api/posts/{post_id}")
    def delete_post(post_id: int):
        need("posts", post_id)
        with db.transaction():  # this runs in a worker thread, the publisher must not start the post in between
            if db.one("SELECT id FROM targets WHERE post_id=? AND status='running'", post_id):
                raise HTTPException(409, "this post is being published right now")
            db.run("DELETE FROM posts WHERE id=?", post_id)
        bus.send("posts")
        return {"ok": True}

    # ------------------------------------------------------------ single targets

    def idle_target(target_id: int, *allowed: str) -> dict:
        target = need("targets", target_id)
        if target["status"] == "running":
            raise HTTPException(409, "this post is being published right now")
        if allowed and target["status"] not in allowed:
            raise HTTPException(409, f"not possible while the status is “{target['status']}”")
        return target

    async def put_away(account_id: int) -> None:
        """The page that was filled in for the user is not needed any more, unless somebody looks at it or it holds another post."""
        if db.one("SELECT id FROM targets WHERE account_id=? AND status='waiting' AND shot<>'' AND error=''", account_id):
            return
        if not browsers.lock(account_id).locked() and not browsers.in_use(account_id):
            await browsers.stop(account_id)

    @app.get("/api/targets/{target_id}/log")
    def target_log(target_id: int):
        need("targets", target_id)
        return [{**line, "message": tr(line["message"])} for line in db.all("SELECT * FROM log WHERE target_id=? ORDER BY id", target_id)]

    @app.post("/api/targets/{target_id}/retry")
    async def retry_target(target_id: int):
        target = idle_target(target_id, "failed", "missed", "uncertain", "cancelled", "queued", "waiting")
        db.update("targets", target_id, status="queued", due_at=clock.iso(clock.now()), attempts=0, committed_at=None, error="", hint="", finished_at=None)
        db.run("UPDATE posts SET status='scheduled', valid_until='', scheduled_at=COALESCE(scheduled_at, ?) WHERE id=?", clock.iso(clock.now()), target["post_id"])
        publisher.log(target_id, "Started again by hand")
        bus.send("posts")
        publisher.wake()
        return need("targets", target_id)

    @app.post("/api/targets/{target_id}/cancel")
    async def cancel_target(target_id: int):
        target = idle_target(target_id, "queued", "waiting", "missed", "failed")
        db.update("targets", target_id, status="cancelled", error="", hint="")
        publisher.log(target_id, "Skipped by you")
        if target["status"] == "waiting":
            await put_away(target["account_id"])
        bus.send("posts")
        return need("targets", target_id)

    @app.post("/api/targets/{target_id}/confirm")
    async def confirm_target(target_id: int, body: ConfirmBody):
        """The user says what happened to a post that needed a human."""
        target = idle_target(target_id, "waiting", "uncertain", "failed", "missed")
        stamp = clock.iso(clock.now())
        if body.posted:
            db.update("targets", target_id, status="done", url=body.url, error="", hint="", finished_at=stamp, committed_at=target["committed_at"] or stamp)
        else:
            db.update("targets", target_id, status="failed", error="Not posted", hint="", finished_at=stamp, committed_at=None)
        publisher.log(target_id, "Confirmed by you: it is online" if body.posted else "Confirmed by you: not posted")
        await put_away(target["account_id"])
        bus.send("posts")
        return need("targets", target_id)

    @app.post("/api/targets/{target_id}/{mode}")
    async def start_target(target_id: int, mode: Literal["rehearse", "assist"]):
        allowed = ("waiting", "failed", "missed", "uncertain", "queued") if mode == "assist" else ()
        async with publisher.for_the_user(idle_target(target_id, *allowed)["account_id"]):
            idle_target(target_id, *allowed)  # it may have been skipped or deleted meanwhile
            try:
                publisher.start_by_hand(target_id, mode)
            except RuntimeError as error:
                raise HTTPException(409, str(error)) from error
        return need("targets", target_id)

    @app.get("/api/shots/{name}")
    def shot(name: str):
        if not re.fullmatch(r"[0-9a-f]{24}\.jpg", name) or not (config.shots_dir / name).is_file():
            raise HTTPException(404, "not found")
        return FileResponse(config.shots_dir / name, media_type="image/jpeg")

    # ------------------------------------------------------------ live events

    @app.get("/api/events")
    async def events(request: Request):
        token = request.cookies.get(COOKIE)

        async def stream():
            queue = bus.subscribe()
            try:
                yield "retry: 3000\n\n"
                while sessions.valid(token) and not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(queue.get(), 20)
                        if event is None:
                            return
                        yield f"data: {json.dumps(event)}\n\n"
                    except TimeoutError:
                        yield ": still here\n\n"
            finally:
                bus.unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    app.include_router(checkup.routes(checks))
    app.include_router(live.routes(watcher))
    app.include_router(backup.routes(config, db, publisher, browsers, sessions, client, COOKIE, _local_name))

    # ------------------------------------------------------------ web interface

    @app.get("/{path:path}")
    def interface(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "not found")
        root = config.web_dir
        try:
            file = (root / path).resolve()
            found = path and file.is_relative_to(root.resolve()) and file.is_file()
        except (OSError, ValueError) as error:  # too long, or with a zero byte
            raise HTTPException(404, "not found") from error
        if found:
            kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
            return FileResponse(file, media_type=kind, headers={"Cache-Control": cache})
        index = root / "index.html"
        if not index.is_file():
            raise HTTPException(404, "the web interface is not built, run: npm run build")
        return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-cache"})

    return app


# ---------------------------------------------------------------- helpers


def _time(value: str, tz: str = ""):
    try:
        return clock.parse(value, tz)
    except ValueError as error:
        raise HTTPException(422, f"not a valid time: {value}") from error


def _zone(value: str):
    try:
        return clock.zone(value)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


def _changed(before: dict) -> str:
    """The time of this change. Never the same twice: “base” tells the versions of a post apart by it, and it only has whole seconds."""
    return clock.iso(max(clock.now(), clock.parse(before["updated_at"]) + timedelta(seconds=1)))


def _rhythm(due: datetime | None, tz: str, repeat: str, before: dict | None) -> dict:
    """What the follow-ups of a repeating post hold on to: the day of the month and the time of day."""
    if due is None:
        return {"repeat_day": 0, "repeat_time": ""}
    local = due.astimezone(clock.zone(tz))
    day, time_of_day = local.day, f"{local:%H:%M}"
    if before and before["scheduled_at"] and (before["timezone"], before["repeat"]) == (tz, repeat):
        # A post of the 31st may be on the 28th now. That is no wish of the user as long as they leave the day alone.
        old = clock.parse(before["scheduled_at"]).astimezone(clock.zone(tz))
        if old.date() == local.date():
            day = before["repeat_day"] or day
            if f"{old:%H:%M}" == time_of_day:
                time_of_day = before["repeat_time"] or time_of_day
    return {"repeat_day": day, "repeat_time": time_of_day}


def _translated(part: Any, key: str = "") -> Any:
    """The catalogue of the platforms in the language of the user."""
    if isinstance(part, dict):
        return {name: _translated(value, name) for name, value in part.items()}
    if isinstance(part, list):
        return [_translated(value, key) for value in part]
    return tr(part) if key in ("label", "help", "note", "risk_note", "setup_help", "leaves") and isinstance(part, str) else part


STATES = ("draft", "live", "scheduled", "running", "uncertain", "waiting", "failed", "missed", "done", "cancelled")


def _post_state(status: str, targets: list[str]) -> str:
    """One word for the whole post, worst news first."""
    if status in ("draft", "live"):
        return status
    for state in ("running", "uncertain", "waiting", "failed", "missed", "queued"):
        if state in targets:
            return "scheduled" if state == "queued" else state
    return "done" if "done" in targets else "cancelled"


def _prune_shots(config: Config, db: Database) -> None:
    """Keep screenshots for 60 days."""
    limit = clock.now().timestamp() - 60 * 86400
    for file in config.shots_dir.glob("*.jpg"):
        if file.stat().st_mtime < limit:
            file.unlink(missing_ok=True)


def main() -> None:
    import uvicorn

    logging.basicConfig(level=os.environ.get("CASTWERK_LOG", "INFO").upper(), format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs full addresses, and that of a Discord webhook is its password
    os.umask(0o077)
    uvicorn.run(
        create_app(), host=os.environ.get("CASTWERK_HOST", "127.0.0.1"), port=int(os.environ.get("CASTWERK_PORT", "8420")),
        proxy_headers=False, server_header=False, timeout_graceful_shutdown=5, log_level="warning",
    )


