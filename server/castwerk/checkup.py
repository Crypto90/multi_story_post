"""Rehearses every post type of every account, so that a changed website shows up before the next planned post.

A check is a rehearsal like that of a post: the driver works in the mode “rehearse”, in which job.commit() raises
StopBeforeSending, and that is the good result. One check runs after the other, and a post always goes first.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import sqlite3
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import clock
from .browser import BrowserBusy
from .language import tr
from .media import _run
from .platforms import DRIVERS
from .platforms.base import Driver, DriverError, Job, Platform, PostType, StopBeforeSending
from .publisher import Publisher, send_notification

LOG = logging.getLogger("castwerk")
LIMIT = 10 * 60  # seconds for one check, plus the time that its files need
LOOK = 3  # seconds between two looks at whether a post needs the account
PATIENCE = 2 * 3600  # how long a run waits for posts without getting on
LATEST = timedelta(hours=24)  # after this, the check of this week is left out

TEXT, TITLE, LINK = "Castwerk check, nothing is published", "Castwerk check", "https://example.com"
CLIP_SECONDS = 8
TOGETHER = {"subreddit": ("flair",)}  # a flair belongs to its community, so both come from the same post
NO_SECRET = ("server", "chat", "handle")  # without these names a message says little

PASSED = "Everything worked up to the last step. Nothing was published."
SIGN_IN_ONLY = "The sign-in works. More cannot be checked here, because this goes through the interface of the phone app."
NOT_STOPPED = "The driver did not stop before the last step."
SIGNED_OUT = "This account is not connected. Sign in or renew its key, then check again."
WINDOW = "The browser window of this account is open. Close it, then check again."
YOUR_TURN = "A post of this account waits for you. Finish it, then check again."
PHONE_TAKEN = "A post waits for you on this phone. Finish it, then check again."
NO_TIME = "This could not be checked in time, because posts or a pause were in the way."
BROKE_OFF = "This check broke off because of a problem in Castwerk itself."


@dataclass(eq=False)
class Item:
    account_id: int
    post_type: str
    weekly: bool = False
    asked: bool = False  # by name, so it also runs when nobody seems to be signed in
    stopped: bool = False
    before: dict | None = None  # the last result, which counts again when the run is stopped


class PostFirst(Exception):
    """A post needs the account, so the check has to start over later."""


class Checkup:
    def __init__(self, publisher: Publisher) -> None:
        self.publisher, self.db, self.bus = publisher, publisher.db, publisher.bus
        self.vault, self.browsers = publisher.vault, publisher.browsers
        self.current: Item | None = None
        self._queue: list[Item] = []
        self._waits = ""  # why nothing happens right now
        self._report: list[tuple[Item, str, str]] | None = None  # (item, status, message) of a weekly run, until somebody stops it
        self._wake = asyncio.Event()

    # ------------------------------------------------------------ what the web interface asks for

    @property
    def running(self) -> bool:
        return bool(self.current or self._queue)

    def uses(self, account_id: int) -> bool:
        """Its window shows the sample right now, so nobody may press a button in it."""
        return self.current is not None and self.current.account_id == account_id and account_id in self.publisher._lent

    def uses_phone(self, address: str) -> bool:
        """The same for a phone, which several accounts can share."""
        item = self.current
        if item is None or not self.uses(item.account_id) or not (account := next(iter(self._accounts(item.account_id)), None)):
            return False
        return _method(account, item.post_type) == "phone" and self.publisher.phone.of(item.account_id).address == address

    def state(self) -> dict:
        found = {(row["account_id"], row["post_type"]): row for row in self.db.all("SELECT * FROM checks")}
        checks = []
        for account in self._accounts():
            platform = DRIVERS[account["platform"]].platform
            for kind in platform.types:
                row = found.get((account["id"], kind.key)) or {}
                checks.append({
                    "account_id": account["id"], "post_type": kind.key, "status": row.get("status", ""), "message": tr(row.get("message", "")),
                    "hint": tr(row.get("hint", "")), "shot": row.get("shot", ""), "checked_at": row.get("checked_at"), "alone": tr(alone(platform, kind)),
                    "sign_in_only": _through_the_app(platform, kind),
                })
        now = self.current and {"account_id": self.current.account_id, "post_type": self.current.post_type}
        return {
            "running": self.running, "current": now, "left": len(self._queue), "waits": tr(self._waits),
            "last_run": self.db.setting("checkup_last"), "next_run": self._next_weekly(), "checks": checks,
        }

    def start(self, account_id: int | None = None, weekly: bool = False) -> bool:
        """Line up every post type whose rehearsal leaves nothing behind. Returns whether there is any."""
        self._report = [] if weekly else None
        before = len(self._queue)
        with self.db.transaction():
            for account in self._accounts(account_id):
                platform = DRIVERS[account["platform"]].platform
                for kind in platform.types:
                    if not alone(platform, kind):
                        self._line_up(Item(account["id"], kind.key, weekly))
            if account_id is None and len(self._queue) > before:
                self.db.set_setting("checkup_last", clock.iso(clock.now()))
        self._changed()
        return self.running

    def start_one(self, account_id: int, post_type: str) -> None:
        """Check this one next. Somebody waits for it, so it does not queue up behind the others."""
        if self._is(self.current, account_id, post_type):
            return
        item = next((item for item in self._queue if self._is(item, account_id, post_type)), None)
        if item:
            self._queue.remove(item)
            self._queue.insert(0, item)
        else:
            item = Item(account_id, post_type)
            self._line_up(item, first=True)
        item.asked = True
        self._changed()

    def stop(self) -> None:
        """The one that runs is finished, all others get their last result back."""
        self._report = None
        if self.current:
            self.current.stopped = True
        for item in self._queue:
            self._restore(item)
        self._queue.clear()
        self._changed()

    @staticmethod
    def _is(item: Item | None, account_id: int, post_type: str) -> bool:
        return item is not None and (item.account_id, item.post_type) == (account_id, post_type)

    def _accounts(self, account_id: int | None = None) -> list[dict]:
        rows = self.db.all("SELECT * FROM accounts WHERE ? IS NULL OR id=? ORDER BY brand_id, platform, label", account_id, account_id)
        return [row for row in rows if row["platform"] in DRIVERS]

    # ------------------------------------------------------------ results

    def _changed(self) -> None:
        self._wake.set()
        self.bus.send("checkup")

    def _line_up(self, item: Item, first: bool = False) -> None:
        item.before = self.db.one("SELECT * FROM checks WHERE account_id=? AND post_type=?", item.account_id, item.post_type)
        self._queue.insert(0 if first else len(self._queue), item)
        self._mark(item, "waiting")

    def _mark(self, item: Item, status: str) -> None:
        self.db.run(
            "INSERT INTO checks(account_id, post_type, status) VALUES(?, ?, ?) ON CONFLICT(account_id, post_type) DO UPDATE SET status=excluded.status",
            item.account_id, item.post_type, status,
        )

    def _save(self, item: Item, status: str, message: str, hint: str = "", shot: str = "") -> None:
        try:
            self._mark(item, status)
            self.db.run(
                "UPDATE checks SET message=?, hint=?, shot=?, checked_at=? WHERE account_id=? AND post_type=?",
                message, hint, shot, clock.iso(clock.now()), item.account_id, item.post_type,
            )
        except sqlite3.Error:  # the account was removed a moment ago, or the disk is full: the others still count
            LOG.exception("the result for account %s, %s could not be saved", item.account_id, item.post_type)
        self.bus.send("checkup")

    def _restore(self, item: Item) -> None:
        """Its message and picture are still there, only the status was changed."""
        if item.before:
            self.db.update("checks", item.before["id"], status=item.before["status"])
        else:
            self.db.run("DELETE FROM checks WHERE account_id=? AND post_type=?", item.account_id, item.post_type)

    def _tidy(self, reason: str) -> None:
        """Nothing may look as if it still ran."""
        self.db.run(
            "UPDATE checks SET status='skipped', message=?, hint='', shot='', checked_at=? WHERE status IN ('waiting', 'running')",
            reason, clock.iso(clock.now()),
        )
        self.bus.send("checkup")

    # ------------------------------------------------------------ the run

    async def run(self) -> None:
        with suppress(sqlite3.Error):  # a full disk
            self._tidy("Castwerk was restarted before this could be checked.")
        while True:
            try:
                self._start_weekly()
                await self._work()
            except Exception:
                LOG.exception("the check-up failed")
            await self._nap(20)

    async def _nap(self, seconds: float) -> None:
        with suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), seconds)
        self._wake.clear()

    async def _work(self) -> None:
        """One check after the other, until nothing is left."""
        if not self._queue:
            return
        moved = time.monotonic()
        while self._queue and time.monotonic() - moved < PATIENCE:
            item = self._next()
            if item is None:
                await self._nap(LOOK)
                continue
            self.current = item
            try:
                result = await self._check(item)
            except Exception:
                LOG.exception("the check of account %s, %s broke off", item.account_id, item.post_type)
                result = {"status": "failed", "message": BROKE_OFF}
            finally:
                self.current = None
            if result:
                moved = time.monotonic()
                self._done(item, **result)
            elif item.stopped:
                self._restore(item)
                self.bus.send("checkup")
            elif self._accounts(item.account_id):  # a post came first
                self._queue.append(item)
                self._mark(item, "waiting")
                self.bus.send("checkup")
        for item in self._queue:
            self._done(item, "skipped", NO_TIME)
        self._queue.clear()
        self._waits = ""
        self._tidy(BROKE_OFF)
        if self._report:
            report, self._report = self._report, None
            await self._tell(report)

    def _done(self, item: Item, status: str, message: str, **more: str) -> None:
        self._save(item, status, message, **more)
        if item.weekly and self._report is not None:
            self._report.append((item, status, message))

    def _next(self) -> Item | None:
        """The first one that can start, or that has a reason why it cannot be checked at all."""
        accounts = {account["id"]: account for account in self._accounts()}
        self._queue = [item for item in self._queue if item.account_id in accounts]
        paused, waits = self.publisher.setting("pause"), ""
        for item in self._queue:
            account = accounts[item.account_id]
            if item.weekly and paused and not item.asked:
                waits = waits or "Waits until Castwerk is no longer paused."
            elif self._obstacle(item, account) or self.publisher.free(account["id"], _method(account, item.post_type)):
                self._queue.remove(item)
                self._waits = ""
                return item
            else:
                waits = "Waits until the planned posts are out."
        if self._waits != waits:
            self._waits = waits
            self.bus.send("checkup")
        return None

    def _obstacle(self, item: Item, account: dict) -> str:
        """Why this one cannot be checked, whatever else happens."""
        if account["status"] != "connected" and not item.asked:
            return SIGNED_OUT
        if self.browsers.in_use(account["id"]):
            return WINDOW
        if self.db.one("SELECT id FROM targets WHERE account_id=? AND status='waiting' LIMIT 1", account["id"]):
            return YOUR_TURN  # somebody is about to press the real button in this account, and must not find the sample there
        if _method(account, item.post_type) == "phone" and self._phone_taken(account["id"]):
            return PHONE_TAKEN
        platform = DRIVERS[account["platform"]].platform
        return self._options(account, platform, platform.type(item.post_type))[1]

    def _phone_taken(self, account_id: int) -> bool:
        phone = self.publisher.phone
        waiting = self.db.all("SELECT t.post_type, a.* FROM targets t JOIN accounts a ON a.id=t.account_id WHERE t.status='waiting'")
        return any(
            row["platform"] in DRIVERS and DRIVERS[row["platform"]].platform.type(row["post_type"]) and _method(row, row["post_type"]) == "phone"
            and phone.of(row["id"]).address == phone.of(account_id).address for row in waiting
        )

    # ------------------------------------------------------------ one check

    async def _check(self, item: Item) -> dict | None:
        """The result for _save(), or None when a post came first."""
        account = self.db.one("SELECT * FROM accounts WHERE id=?", item.account_id)
        if reason := self._obstacle(item, account):
            return {"status": "skipped", "message": reason}
        driver = DRIVERS[account["platform"]]
        kind = driver.platform.type(item.post_type)
        method = _method(account, item.post_type)
        warnings: list[str] = []
        shots = [""]

        def log(message: str, level: str = "info", shot: str = "") -> None:
            warnings.extend([message] if level == "warning" else [])
            shots.extend([shot] if shot else [])

        self._mark(item, "running")
        self.bus.send("checkup")
        try:
            job = await self._job(account, driver, kind, log)
            # Making the files took a while, so everything is asked again.
            account = self.db.one("SELECT * FROM accounts WHERE id=?", item.account_id)
            if account is None or not self.publisher.free(account["id"], method):
                return None
            if reason := self._obstacle(item, account):
                return {"status": "skipped", "message": reason}
            async with self.publisher.borrow(account["id"], method):
                try:
                    await self._drive(driver, job, method)
                finally:
                    if driver.platform.method == "browser" and method != "phone" and not self.browsers.in_use(account["id"]):
                        await self.browsers.stop(account["id"])  # closed already, unless the driver hangs
        except PostFirst:
            return None
        except StopBeforeSending as stop:
            self.publisher._works(account["id"])
            message = SIGN_IN_ONLY if _through_the_app(driver.platform, kind) else PASSED
            result = {"status": "passed", "message": message, "hint": " ".join(warnings), "shot": getattr(stop, "shot", "")}
        except BrowserBusy:  # somebody opened the window a moment ago
            return {"status": "skipped", "message": WINDOW}
        except Exception as error:
            message, hint = self.publisher.explain(f"the check of account {account['id']}, {kind.key}", account, error)
            result = {"status": "failed", "message": message, "hint": hint, "shot": getattr(error, "shot", "")}
        else:
            result = {"status": "failed", "message": NOT_STOPPED, "hint": "Look at the account: the sample may be online."}
        result["shot"] = result.get("shot") or shots[-1]
        return {**result, "message": self._hide(result["message"], account), "hint": self._hide(result["hint"], account)}

    async def _drive(self, driver: Driver, job: Job, method: str) -> None:
        """Let the driver work, but not forever, and not while a post waits for its account."""

        async def work() -> None:
            if driver.verify:  # some drivers talk to the platform for the first time when they send
                await driver.verify(job.secrets, job.options)
            await driver.publish(job)

        task, end = asyncio.create_task(work()), time.monotonic() + LIMIT + job.patience
        try:
            while not (await asyncio.wait({task}, timeout=LOOK))[0]:
                if self.publisher.needed(job.account["id"], method):
                    raise PostFirst
                if time.monotonic() > end:
                    raise DriverError("this check took too long", hint="The site may be slow today, or it waits for something. Open the account and look.")
            if task.cancelled():
                raise RuntimeError("the driver gave up")
            task.result()
        finally:
            task.cancel()
            await asyncio.wait({task}, timeout=60)  # it closes its page. If it hangs, closing the browser ends it
            if task.done() and not task.cancelled():
                task.exception()

    def _hide(self, text: str, account: dict) -> str:
        """Without the credentials of the account, also where a driver quotes what the platform said."""
        try:
            secrets = {key: value for key, value in self.vault.open(account["secrets"]).items() if key not in NO_SECRET}
        except ValueError:
            return text
        return self.vault.hide(text, self.vault.seal(secrets))

    # ------------------------------------------------------------ the sample

    def _options(self, account: dict, platform: Platform, kind: PostType) -> tuple[dict, str]:
        """The options of the sample, and what is missing for it."""
        options = platform.options(kind, account["options"], {})
        for option in kind.options:
            if option.kind == "answers" and option.required:
                options[option.key] = [f"Answer {number}" for number in range(1, option.min_items + 1)]
            elif option.key == "visibility" and kind.leaves and any(value == "private" for value, _ in option.choices):
                options[option.key] = "private"  # what stays behind must not be seen by anybody
            elif option.required and option.key != "title" and not option.default and not options.get(option.key):
                post = self.db.one(
                    "SELECT options FROM targets WHERE account_id=? AND trim(coalesce(json_extract(options, ?), ''))<>'' ORDER BY id DESC LIMIT 1",
                    account["id"], f"$.{option.key}",
                )
                if not post:
                    return options, f"Choose a {option.label.lower()} once in a post, then this can be checked."
                options |= {key: post["options"][key] for key in (option.key, *TOGETHER.get(option.key, ())) if post["options"].get(key)}
        return options, ""

    async def _job(self, account: dict, driver: Driver, kind: PostType, log) -> Job:
        def never() -> None:
            raise RuntimeError("a check must not publish anything")

        options = self._options(account, driver.platform, kind)[0]
        files = await self.publisher.convert(kind, options, await self._media(kind))
        return Job(
            account=account, secrets=self.vault.open(account["secrets"]), post_type=kind.key, text=TEXT if kind.max_text else "", title=TITLE,
            link=LINK if kind.needs_link else "", options=options, files=files, config=self.publisher.config, browsers=self.browsers,
            phone=self.publisher.phone, mode="rehearse", log=log, _commit=never, _uncommit=lambda: None,
        )

    async def _media(self, kind: PostType) -> list[dict]:
        """Files like those of the media library, but not in it. The pipeline gives them the shape that the type wants."""
        rule, poll = kind.rule, any(option.kind == "answers" and option.required for option in kind.options)
        count = max(rule.min_count, 2 if rule.bind else 0 if poll else min(1, rule.max_count))
        if "image" not in rule.kinds:
            return [await self._clip()] if count else []
        return [await self._picture(number) for number in range(1, count + 1)]

    async def _picture(self, number: int, size: tuple[int, int] = (1080, 1350)) -> dict:
        path = self.publisher.config.cache_dir / f"check-{number}-{size[1]}.jpg"
        if not path.exists():
            part = path.with_suffix(".part.jpg")
            await asyncio.to_thread(_draw, part, size, number)
            os.replace(part, path)
        return await asyncio.to_thread(_item, path, "image", "image/jpeg", size, 0)

    async def _clip(self) -> dict:
        size = (1080, 1920)
        path = self.publisher.config.cache_dir / "check.mp4"
        if not path.exists():
            still, part = await self._picture(1, size), path.with_suffix(".part.mp4")
            await _run(
                "ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", "30", "-i", still["file"], "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=44100",
                "-t", str(CLIP_SECONDS), "-vf", "hue=H=t/2,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac",
                "-movflags", "+faststart", str(part), timeout=300,
            )
            os.replace(part, path)
        return await asyncio.to_thread(_item, path, "video", "video/mp4", size, CLIP_SECONDS)

    # ------------------------------------------------------------ every week

    def plan(self) -> dict | None:
        """The day and time of the weekly run, and since when they are chosen. Also called when the settings are saved."""
        setting = self.publisher.setting
        chosen = self.db.setting("checkup_plan")
        if setting("checkup") != "weekly":
            if chosen:
                self.db.set_setting("checkup_plan", None)
            return None
        plan = [setting("checkup_day"), setting("checkup_time"), setting("timezone")]
        if not chosen or chosen["plan"] != plan:
            chosen = {"plan": plan, "since": clock.iso(clock.now())}
            self.db.set_setting("checkup_plan", chosen)
        return chosen

    def _next_weekly(self) -> str | None:
        plan = self.db.setting("checkup_plan")
        if not plan or self.publisher.setting("checkup") != "weekly":
            return None
        moment = _last_moment(clock.now(), *plan["plan"], weeks=1)
        if _week(moment) == self.db.setting("checkup_week"):  # it ran in this week already, and then the day was changed
            moment = _last_moment(clock.now(), *plan["plan"], weeks=2)
        return clock.iso(moment)

    def _start_weekly(self) -> None:
        if not (chosen := self.plan()):
            return
        setting, now = self.publisher.setting, clock.now()
        moment = _last_moment(now, *chosen["plan"])  # a time that was over before it was chosen does not count
        week = _week(moment)
        if setting("pause") or now - moment > LATEST or clock.iso(moment) < chosen["since"] or self.db.setting("checkup_week") == week:
            return
        self.db.set_setting("checkup_week", week)  # before the first check, so that a restart does not begin again
        self.start(weekly=True)

    async def _tell(self, results: list[tuple[Item, str, str]]) -> None:
        """One message about the whole run."""
        address, wanted = self.publisher.setting("notify_url"), self.publisher.setting("notify_on")
        red = [(item, message) for item, status, message in results if status == "failed"]
        lost: set[int] = set()
        for item, _, message in results:  # nobody is signed in, so no post would go out there. Said once for each account
            if message == SIGNED_OUT and item.account_id not in lost:
                lost.add(item.account_id)
                red.append((item, message))
        if not address or wanted == "never" or wanted == "problems" and not red:
            return
        code, skipped = self.publisher.language(), sum(status == "skipped" and message != SIGNED_OUT for _, status, message in results)
        few = ("The weekly check found no problems.", "The weekly check found one problem.")
        lines = [tr(few[len(red)] if len(red) < 2 else f"The weekly check found {len(red)} problems.", code)]
        if skipped:
            lines.append(tr(f"Post types that could not be checked: {skipped}.", code))
        accounts = {account["id"]: account for account in self._accounts()}
        for item, message in red[:10]:
            if account := accounts.get(item.account_id):
                platform = DRIVERS[account["platform"]].platform
                where = "" if message == SIGNED_OUT else f", {tr(platform.type(item.post_type).label, code)}"
                lines.append(f"{account['label']} ({platform.name}){where}: {tr(message, code)}")
        await send_notification(address, "\n".join(lines))


def _method(account: dict, post_type: str) -> str:
    platform = DRIVERS[account["platform"]].platform
    return platform.type(post_type).method or platform.method


def _through_the_app(platform: Platform, kind: PostType) -> bool:
    return platform.method == "browser" and kind.method == "token"


def alone(platform: Platform, kind: PostType) -> str:
    """Why this type is only checked when somebody asks for it by name, or nothing."""
    if (kind.method or platform.method) == "phone":
        return "This check takes over the screen of the phone, so it only runs when you start it here."
    return f"This check leaves {kind.leaves}, so it only runs when you start it here." if kind.leaves else ""


def _week(moment: datetime) -> str:
    return f"{moment:%G-W%V}"


def _last_moment(now: datetime, weekday: int, time_of_day: str, timezone: str, weeks: int = 0) -> datetime:
    """When this weekday and time was last, on the clock of this time zone, or this many weeks later."""
    where = clock.zone(timezone)
    local = now.astimezone(where).replace(tzinfo=None)
    hour, minute = map(int, time_of_day.split(":"))
    moment = local.replace(hour=hour, minute=minute, second=0, microsecond=0) - timedelta(days=(local.weekday() - weekday) % 7)
    if moment.replace(tzinfo=where) > now:
        moment -= timedelta(days=7)
    return (moment + timedelta(weeks=weeks)).replace(tzinfo=where)


def _draw(path: Path, size: tuple[int, int], number: int) -> None:
    from PIL import Image, ImageDraw, ImageFont

    picture = Image.new("RGB", size, ("#17724b", "#2f5d8a")[number % 2])
    draw, (width, height) = ImageDraw.Draw(picture), size
    for text, at, letters in ((TITLE, 0.42, 96), ("Nothing is published", 0.5, 56), (str(number), 0.62, 150)):
        draw.text((width / 2, height * at), text, "white", font=ImageFont.load_default(letters), anchor="mm")
    picture.save(path, "JPEG", quality=90)


def _item(path: Path, kind: str, mime: str, size: tuple[int, int], duration: float) -> dict:
    os.utime(path)  # the housekeeping deletes what was not used for the longest time
    content = path.read_bytes()
    return {
        "id": 0, "name": path.name, "file": str(path), "kind": kind, "mime": mime, "width": size[0], "height": size[1], "duration": duration,
        "size": len(content), "sha256": hashlib.sha256(content).hexdigest(), "pages": 0,
    }


# ---------------------------------------------------------------- the web interface


class CheckupBody(BaseModel):
    account_id: int | None = None  # empty: all accounts
    post_type: str = Field(default="", max_length=100)  # empty: all that leave nothing behind


def routes(checkup: Checkup) -> APIRouter:
    router = APIRouter()

    @router.get("/api/checkup")
    async def state():
        return checkup.state()

    @router.post("/api/checkup")
    async def start(body: CheckupBody):
        account = None
        if body.account_id is not None:
            account = next(iter(checkup._accounts(body.account_id)), None)
            if account is None:
                raise HTTPException(404, "not found")
        if body.post_type:
            if account is None:
                raise HTTPException(422, "choose an account for this post type")
            if not DRIVERS[account["platform"]].platform.type(body.post_type):
                raise HTTPException(422, "this post type does not exist any more")
            checkup.start_one(account["id"], body.post_type)
        elif checkup.running:
            raise HTTPException(409, "a check is running already, wait for it or stop it first")
        elif not checkup.start(body.account_id):
            raise HTTPException(409, "here every post type has to be started by itself: open the list and choose one")
        return checkup.state()

    @router.delete("/api/checkup")
    async def stop():
        checkup.stop()
        return checkup.state()

    return router
