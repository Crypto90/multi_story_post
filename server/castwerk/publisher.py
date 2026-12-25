"""Decides what is due, runs the drivers and keeps the promise that nothing is posted twice.

Life of a target:

    draft -> queued -> running -> done
                          |-> queued     failed before anything was sent, will be tried again
                          |-> failed     nothing was sent, trying again will not help
                          |-> uncertain  failed after the send button: a human has to look
    queued -> waiting   assist mode: the user finishes the post in the live browser window
    queued -> missed    the server was off for too long
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import sqlite3
import time
import traceback
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from . import clock, live
from .browser import BrowserError, Browsers
from .config import Config
from .db import Database
from .events import Bus
from .language import tr
from .media import DOCUMENT_TYPES, VIDEO_TYPES, MediaError, Pipeline
from .phone import Phone, PhoneError
from .platforms import DRIVERS
from .platforms.base import (
    DriverError,
    File,
    Job,
    NeedsHuman,
    NeedsLogin,
    Rejected,
    Result,
    StopBeforeSending,
)
from .vault import Vault

LOG = logging.getLogger("castwerk")
MAX_ATTEMPTS = 4
RETRY_MINUTES = (2, 10, 30)
JOB_TIMEOUT = 60 * 60  # plus the time that large files need
WARM = timedelta(hours=3)
KEEP_FREE = 10  # minutes before a post in which nothing else may start to use its account
SETTINGS = {
    "grace_minutes": 90,  # how late a post may still go out after the server was off
    "timezone": "Europe/Berlin",
    "notify_url": "",
    "notify_on": "problems",  # problems | all | never
    "cache_gb": 5,
    "pause": False,
    "language": "",  # empty: that of the browser
    "checkup": "never",  # never | weekly
    "checkup_day": 0,  # 0 = Monday
    "checkup_time": "10:00",
}
YOUR_TURN = "It is time: let Castwerk fill it in, check it, then press the button."
ENDS = {  # what the log says at the end when there is no error
    "done": "The post is online", "uncertain": "Nobody knows whether the post is online", "failed": "The post did not go out",
    "missed": "The post was missed", "waiting": "The post waits for you",
}
FINAL = ("done", "failed", "uncertain", "missed", "cancelled")


class Places(asyncio.Semaphore):
    """How many may work at the same time, and how many wait for a place."""

    waiting = 0

    async def acquire(self) -> bool:
        self.waiting += 1
        try:
            return await super().acquire()
        finally:
            self.waiting -= 1


class Publisher:
    def __init__(self, config: Config, db: Database, bus: Bus, vault: Vault, browsers: Browsers, pipeline: Pipeline, phone: Phone) -> None:
        self.config, self.db, self.bus = config, db, bus
        self.vault, self.browsers, self.pipeline, self.phone = vault, browsers, pipeline, phone
        self._wake = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._notices: set[asyncio.Task] = set()  # asyncio itself only keeps weak references
        self._running: dict[int, asyncio.Task] = {}  # target id -> task
        self._busy_accounts: set[int] = set()
        self._lent: set[int] = set()  # those of them that borrow() has taken
        self._wanted: Counter[int] = Counter()  # how many times the user wants to use one of them right now
        self._warm: set[tuple[int, str]] = set()  # posts whose files are converted already
        self._warming: asyncio.Task | None = None
        self.beat = time.monotonic()  # the last sign of life of the main loop
        self._limits = {
            "browser": Places(config.max_browsers),
            "token": Places(4),
            "phone": Places(1),
        }

    def setting(self, key: str):
        return self.db.setting(key, SETTINGS[key])

    def wake(self) -> None:
        """Look for due posts now. May be called from any thread."""
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._wake.set)

    # ------------------------------------------------------------ main loop

    def recover(self) -> None:
        """Sort out what was running when the server stopped, or when the disk was too full to write down how it ended."""
        for target in self.db.all("SELECT * FROM targets WHERE status='running'"):
            if target["id"] in self._running:
                continue
            if target["resume"]:  # only a rehearsal or a fill-in: it must not turn into a real post
                self.db.update("targets", target["id"], status=target["resume"], resume="")
            elif target["committed_at"]:
                self._finish(
                    target["id"], "uncertain", error="Castwerk was interrupted while this post was being sent",
                    hint="Look at the account: if the post is online, mark it as posted. Otherwise post it again.",
                )
            elif target["attempts"] >= MAX_ATTEMPTS:
                self._finish(
                    target["id"], "failed", error="Castwerk was interrupted again during the last try",
                    hint="The files of this post may be too much for this computer.",
                )
            else:
                self.db.update("targets", target["id"], status="queued")

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        while True:
            self.beat = time.monotonic()
            for step in (self.recover, self.tick):
                try:
                    step()
                except Exception:
                    LOG.exception("scheduler %s failed", step.__name__)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), 10)
            except TimeoutError:
                pass

    async def stop(self) -> None:
        tasks = [*self._running.values(), *filter(None, [self._warming])]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._notices:
            await asyncio.wait(self._notices, timeout=5)

    def tick(self) -> None:
        now = clock.now()
        self._continue_series(now)
        late = clock.iso(now - timedelta(minutes=self.setting("grace_minutes")))
        fading = clock.iso(now - timedelta(minutes=self.setting("grace_minutes") / 2))
        # A post that is worked on is not late, also when Castwerk is restarted in the middle of a long video.
        self.db.run("UPDATE targets SET due_at=? WHERE status='running' AND resume='' AND due_at < ?", clock.iso(now), fading)
        if self.setting("pause"):
            return
        due = self.db.all(
            "SELECT t.*, a.platform, a.options AS account_options, a.status AS account_status, p.valid_until FROM targets t"
            " JOIN accounts a ON a.id = t.account_id JOIN posts p ON p.id = t.post_id"
            " WHERE t.status='queued' AND t.due_at <= ? ORDER BY COALESCE(p.scheduled_at, t.due_at), t.id",
            clock.iso(now),
        )
        for target in due:
            try:
                if target["account_id"] in self._busy_accounts and target["id"] not in self._running:
                    self._hold(target, "Waits until the post before it is finished.")
                    if late <= target["due_at"] < fading:  # Castwerk itself is in the way, so this does not count as late
                        self.db.update("targets", target["id"], due_at=clock.iso(now))
                    continue
                self._start(target, now, late)
            except Exception:  # one broken post must not stop all others
                LOG.exception("target %s could not be started", target["id"])

        if self._warming is None or self._warming.done():
            self._warming = asyncio.create_task(self._convert_early()) if self._loop else None

    async def _convert_early(self) -> None:
        """Convert the files of the next hours, so that a long video goes out on time and not an hour late."""
        while True:  # look again after each post: it may take an hour, and others were added or deleted meanwhile
            now = clock.now()
            coming = self.db.all(
                "SELECT t.*, a.platform, a.options AS account_options, p.media, p.updated_at FROM targets t"
                " JOIN accounts a ON a.id = t.account_id JOIN posts p ON p.id = t.post_id"
                " WHERE t.status='queued' AND t.due_at > ? AND t.due_at <= ? ORDER BY t.due_at, t.id",
                clock.iso(now), clock.iso(now + WARM),
            )
            self._warm &= {(target["id"], target["updated_at"]) for target in coming}
            target = next((target for target in coming if (target["id"], target["updated_at"]) not in self._warm), None)
            if target is None:
                return
            self._warm.add((target["id"], target["updated_at"]))
            driver = DRIVERS.get(target["platform"])
            kind = driver.platform.type(target["post_type"]) if driver else None
            if kind:
                try:
                    await self._files(kind, driver.platform.options(kind, _loads(target["account_options"]), target["options"]), target["media"], early=True)
                except (MediaError, OSError) as error:  # it is reported when the post is due, the file may be replaced until then
                    LOG.info("the files of target %s cannot be converted yet: %s", target["id"], error)

    def _hold(self, target: dict, reason: str) -> None:
        """Say why a post is not out yet, unless there is an error to show."""
        if target["hint"] != reason and not target["error"]:
            self.db.update("targets", target["id"], hint=reason)
            self._changed(target["id"])

    def _start(self, target: dict, now: datetime, late: str) -> None:
        if target["id"] in self._running or target["account_id"] in self._busy_accounts:  # the one before it has just started
            return
        if target["due_at"] < late:
            self._finish(
                target["id"], "missed", error="This post could not go out at the planned time",
                hint="Castwerk was off or paused, or the account was in use. Publish it now or pick a new time.",
            )
            return
        if target["valid_until"] and clock.iso(now) > target["valid_until"]:
            self._finish(target["id"], "missed", error="This post was for your stream, and it could not go out in time", hint="Publish it now if it still fits.")
            return
        if self.browsers.in_use(target["account_id"]):
            self._hold(target, "Waits until the window of this account is closed.")
            return
        driver = DRIVERS.get(target["platform"])
        if driver is None:
            self._finish(target["id"], "failed", error=f"{target['platform']} is not supported any more")
            return
        options = _loads(target["account_options"])
        kind = driver.platform.type(target["post_type"])
        if (target["options"].get("mode") or options.get("mode") or (kind and kind.default_mode) or driver.platform.default_mode) == "assist":
            self._hand_over(target)
            return
        if wait := self._pace(target, driver.platform, options, now):
            if target["valid_until"] and clock.iso(wait) > target["valid_until"]:
                self._finish(
                    target["id"], "missed", error="The limits in the settings of this account did not allow this post while your stream was on",
                    hint="Publish it now if it still fits, or raise the limits.",
                )
                return
            moment = f"{wait.astimezone(clock.zone(self.setting('timezone'))):%Y-%m-%d %H:%M}"
            self.db.update("targets", target["id"], due_at=clock.iso(wait), hint="Waits because of the limits in the settings of this account.")
            self.log(target["id"], f"Waits until {moment} to respect the limits of this account")
            self._changed(target["id"])
            return
        self._launch(target["id"], target["account_id"], "auto")

    def _pace(self, target: dict, platform, options: dict, now: datetime) -> datetime | None:
        """When this account may post next, or None for right now."""
        gap, limit = (
            int(getattr(platform, key) if options.get(key) in (None, "") else options[key]) for key in ("min_gap_minutes", "daily_limit")
        )
        sent = [
            clock.parse(row["committed_at"])
            for row in self.db.all(
                "SELECT committed_at FROM targets WHERE account_id=? AND id<>? AND committed_at IS NOT NULL AND committed_at > ?"
                " ORDER BY committed_at DESC",
                target["account_id"], target["id"], clock.iso(now - timedelta(hours=24)),
            )
        ]
        if limit and len(sent) >= limit:
            return sent[limit - 1] + timedelta(hours=24, seconds=30)
        if gap and sent and sent[0] + timedelta(minutes=gap) > now:
            return sent[0] + timedelta(minutes=gap)
        return None

    # ------------------------------------------------------------ repeating posts

    def _continue_series(self, now: datetime) -> None:
        """When a repeating post comes due, plan the next one as an independent copy."""
        for post in self.db.all(
            "SELECT * FROM posts WHERE repeat<>'' AND repeated=0 AND status='scheduled' AND scheduled_at <= ?", clock.iso(now)
        ):
            try:
                self._continue_one(post, now)
            except Exception:
                LOG.exception("post %s could not be repeated", post["id"])

    def _continue_one(self, post: dict, now: datetime) -> None:
        local = clock.parse(post["scheduled_at"]).astimezone(clock.zone(post["timezone"]))
        anchor, time_of_day = post["repeat_day"] or local.day, post["repeat_time"] or f"{local:%H:%M}"
        due = clock.next_occurrence(clock.parse(post["scheduled_at"]), post["repeat"], post["timezone"], now, anchor, time_of_day)
        with self.db.transaction():
            targets = self.db.all("SELECT * FROM targets WHERE post_id=?", post["id"])  # “skip this one” only skips this one
            if not targets or post["repeat_until"] and clock.iso(due) > post["repeat_until"]:
                self.db.update("posts", post["id"], repeat="")  # the series ends here
                return
            self.db.update("posts", post["id"], repeated=1)
            stamp = clock.iso(now)
            copy = self.db.insert(
                "posts", brand_id=post["brand_id"], title=post["title"], text=post["text"], link=post["link"],
                media=post["media"], status="scheduled", scheduled_at=clock.iso(due), timezone=post["timezone"],
                repeat=post["repeat"], repeat_day=anchor, repeat_time=time_of_day, repeat_until=post["repeat_until"],
                created_at=stamp, updated_at=stamp,
            )
            for target in targets:
                self.db.insert(
                    "targets", post_id=copy, account_id=target["account_id"], post_type=target["post_type"],
                    options=target["options"], status="queued", due_at=clock.iso(due),
                )
        self.bus.send("posts")

    # ------------------------------------------------------------ everything that is not a post

    def _due(self, account_id: int, minutes: int = 0) -> bool:
        soon = clock.iso(clock.now() + timedelta(minutes=minutes))
        return not self.setting("pause") and bool(
            self.db.one("SELECT id FROM targets WHERE account_id=? AND status='queued' AND due_at <= ? LIMIT 1", account_id, soon)
        )

    def free(self, account_id: int, method: str) -> bool:
        """Whether something else may use this account: no post works with it or needs it soon, and there is a place left."""
        return account_id not in self._busy_accounts and account_id not in self._wanted and not self._limits[method].locked() and not self._due(account_id, KEEP_FREE)

    def needed(self, account_id: int, method: str) -> bool:
        """Whether a post or the user waits for what borrow() has taken."""
        return self._limits[method].waiting > 0 or account_id in self._wanted or self._due(account_id)

    @asynccontextmanager
    async def for_the_user(self, account_id: int, seconds: float = 20) -> AsyncIterator[None]:
        """The user wants to use this account now. Whoever has borrowed it gives it back, as for a post that is due, and
        nobody borrows it again before the end of the block."""
        self._wanted[account_id] += 1
        try:
            async with asyncio.timeout(seconds):
                while account_id in self._lent:
                    await asyncio.sleep(0.1)
        except TimeoutError:
            pass
        try:
            yield
        finally:
            self._wanted[account_id] -= 1
            self._wanted += Counter()  # without the zeros

    @asynccontextmanager
    async def borrow(self, account_id: int, method: str) -> AsyncIterator[None]:
        """Use an account that is free() for something else. Its posts wait meanwhile."""
        if account_id in self._busy_accounts:
            raise RuntimeError("this account is busy with another post or a check")
        self._busy_accounts.add(account_id)
        self._lent.add(account_id)
        try:
            self.bus.send("accounts")
            async with self._limits[method]:
                yield
        finally:
            self._busy_accounts.discard(account_id)
            self._lent.discard(account_id)
            self.bus.send("accounts")
            self.wake()

    # ------------------------------------------------------------ one job

    def log(self, target_id: int, message: str, level: str = "info", shot: str = "") -> None:
        try:
            self.db.insert("log", target_id=target_id, at=clock.iso(clock.now()), level=level, message=message, shot=shot)
        except sqlite3.OperationalError as error:  # a full disk: telling the user is more important than this line
            LOG.error("target %s: %s (not saved: %s)", target_id, message, error)
        self.bus.send("log", target=target_id)

    def _changed(self, target_id: int) -> None:
        self.bus.send("target", target=target_id)

    def _finish(self, target_id: int, status: str, url: str = "", error: str = "", hint: str = "", shot: str = "") -> None:
        self.db.update(
            "targets", target_id, status=status, url=url, error=error, hint=hint, shot=shot, finished_at=clock.iso(clock.now())
        )
        self.log(target_id, error or ENDS.get(status, status), "error" if error else "info", shot)
        self._changed(target_id)
        self._notify_soon(target_id, status, url, error)

    def _hand_over(self, target: dict) -> None:
        self.db.update("targets", target["id"], status="waiting", error="", hint=YOUR_TURN, shot="")
        self.log(target["id"], "It is time: waiting for you to finish this post")
        self._changed(target["id"])
        self._notify_soon(target["id"], "waiting", "", "")

    def _launch(self, target_id: int, account_id: int, mode: str) -> None:
        self._busy_accounts.add(account_id)
        task = asyncio.create_task(self._execute(target_id, mode), name=f"target-{target_id}")
        self._running[target_id] = task

        def finished(task: asyncio.Task) -> None:
            self._running.pop(target_id, None)
            self._busy_accounts.discard(account_id)
            if not task.cancelled() and task.exception():  # a full disk: the next regular look tries again, not this moment
                LOG.error("target %s could not be finished: %s", target_id, task.exception())
            else:
                self.wake()

        task.add_done_callback(finished)

    def start_by_hand(self, target_id: int, mode: str) -> None:
        """Rehearse a target or fill it in for the user. Called by the web interface."""
        target = self.db.one("SELECT * FROM targets WHERE id=?", target_id)
        if target is None:
            raise KeyError(target_id)
        if target_id in self._running or target["account_id"] in self._busy_accounts:
            raise RuntimeError("this account is busy with another post or a check")
        if self.db.one("SELECT platform FROM accounts WHERE id=?", target["account_id"])["platform"] not in DRIVERS:
            raise RuntimeError("this platform is not supported any more")
        self._launch(target_id, target["account_id"], mode)

    async def _files(self, kind, options: dict, shared: list[int], early: bool = False) -> list[File]:
        """The files of a post, converted to what the post type accepts."""
        items = [self.db.one("SELECT * FROM media WHERE id=?", number) for number in (shared if options.get("media") is None else options["media"])]
        if None in items:
            raise MediaError("a file of this post was deleted from the media library")
        return await self.convert(kind, options, items, early)

    async def convert(self, kind, options: dict, items: list[dict], early: bool = False) -> list[File]:
        files, alts, rule = [], options.get("alt") or {}, kind.rule
        for item in items:
            if not files:
                rule = kind.rule.like(item)
            path = await self.pipeline.prepare(item, rule, options.get("fit") or "auto", early)
            suffix = path.suffix.lower()
            files.append(File(path, "video" if suffix in VIDEO_TYPES else "document" if suffix in DOCUMENT_TYPES else "image", alts.get(str(item["id"]), "")))
        if rule.bind and files and all(file.kind == "image" for file in files):
            return [File(await self.pipeline.bind([file.path for file in files], rule), "document")]
        return files

    async def _job(self, target: dict, account: dict, post: dict, driver, mode: str) -> Job:
        kind = driver.platform.type(target["post_type"])
        if kind is None:
            raise DriverError(f"{driver.platform.name} has no post type called {target['post_type']}")
        if post["status"] == "live":  # rehearsed before there is a stream that could tell its title
            post, target = live.filled(post, target["options"], live.SAMPLE)[0], {**target, "options": live.filled(post, target["options"], live.SAMPLE)[1]}
        options = driver.platform.options(kind, account["options"], target["options"])
        files = await self._files(kind, options, post["media"])
        target_id = target["id"]

        def commit() -> None:
            self.db.update("targets", target_id, committed_at=clock.iso(clock.now()))

        def uncommit() -> None:
            self.db.update("targets", target_id, committed_at=None)

        return Job(
            account=account, secrets=self.vault.open(account["secrets"]), post_type=target["post_type"],
            text=target["options"].get("text") if target["options"].get("text") is not None else post["text"],
            title=target["options"].get("title") or post["title"], link=target["options"].get("link") or post["link"],
            options=options, files=files, config=self.config, browsers=self.browsers, phone=self.phone, mode=mode,
            log=lambda message, level="info", shot="": self.log(target_id, message, level, shot),
            _commit=commit, _uncommit=uncommit,
        )

    async def _execute(self, target_id: int, mode: str) -> None:
        target = self.db.one("SELECT * FROM targets WHERE id=?", target_id)
        if target is None or mode == "auto" and (target["status"] != "queued" or target["due_at"] > clock.iso(clock.now())):
            return  # deleted, cancelled or moved a moment ago
        account = self.db.one("SELECT * FROM accounts WHERE id=?", target["account_id"])
        post = self.db.one("SELECT * FROM posts WHERE id=?", target["post_id"])
        driver = DRIVERS[account["platform"]]
        before = target["status"]
        attempts = target["attempts"] + (1 if mode == "auto" else 0)
        claimed = self.db.run(
            "UPDATE targets SET status='running', attempts=?, error='', hint='', resume=?, committed_at=CASE WHEN ? THEN NULL ELSE committed_at END"
            " WHERE id=? AND status=?", attempts, "" if mode == "auto" else before, mode == "auto", target_id, before,
        )
        if not claimed:
            return
        self.log(target_id, {"auto": f"Publishing (attempt {attempts})", "assist": "Filling in the post for you", "rehearse": "Rehearsal: nothing will be sent"}[mode])
        self._changed(target_id)
        kind = driver.platform.type(target["post_type"])
        method = (kind.method if kind else "") or driver.platform.method
        if method == "phone" or mode == "assist":
            self._displace(target_id, account["id"], method)
        try:
            job = await self._job(target, account, post, driver, mode)
            async with self._limits[method]:
                result = await asyncio.wait_for(driver.publish(job), JOB_TIMEOUT + job.patience)
        except StopBeforeSending as stop:
            shot = getattr(stop, "shot", "")
            self._works(account["id"])
            if mode == "rehearse":
                passed = "Rehearsal passed: everything is filled in, nothing was sent"
                self.db.update("targets", target_id, status=self._resume(target_id, before), resume="", hint=passed, shot=shot)
                self.log(target_id, passed, "success", shot)
            else:
                self.db.update(
                    "targets", target_id, status="waiting", resume="", shot=shot,
                    hint="Everything is filled in. Check it, press the button on the page, then confirm here.",
                )
                self.log(target_id, "Filled in, waiting for you to press the button", "success", shot)
            self._changed(target_id)
        except asyncio.CancelledError:
            self._interrupted(target_id, self._resume(target_id, before) if mode != "auto" else "queued")
            raise
        except Exception as error:
            self._failed(target_id, account, error, mode, before, attempts)
        else:
            result = result or Result()
            if mode != "auto":  # the driver never called commit(), so nobody knows what it pressed
                self.db.update("targets", target_id, resume="")
                self._finish(
                    target_id, "uncertain", url=result.url, error="The driver did not stop before the last step",
                    hint="Look at the account: the post may be online.",
                )
                return
            self.db.run("UPDATE targets SET committed_at=COALESCE(committed_at, ?) WHERE id=?", clock.iso(clock.now()), target_id)
            for warning in result.warnings:
                self.log(target_id, warning, "warning")
            self._finish(target_id, "done", url=result.url, hint=" ".join(result.warnings))
            self._works(account["id"])

    def _displace(self, target_id: int, account_id: int, method: str) -> None:
        """What was filled in for another post gives way to this one. Whoever opens the window for that post would press the
        button of the wrong one."""
        for other in self.db.all(
            "SELECT t.id, t.account_id, t.post_type, a.platform FROM targets t JOIN accounts a ON a.id=t.account_id"
            " WHERE t.status='waiting' AND t.shot<>'' AND t.id<>?", target_id,
        ):
            driver = DRIVERS.get(other["platform"])
            kind = driver.platform.type(other["post_type"]) if driver else None
            if not kind or (kind.method or driver.platform.method) != method:
                continue
            if other["account_id"] == account_id or method == "phone" and self.phone.of(other["account_id"]).address == self.phone.of(account_id).address:
                self.db.update("targets", other["id"], shot="", hint=YOUR_TURN)
                self._changed(other["id"])

    def _resume(self, target_id: int, before: str) -> str:
        """What comes after a rehearsal. The stream may have started in the middle of it, then the post is due now."""
        row = self.db.one("SELECT resume FROM targets WHERE id=?", target_id)
        return row["resume"] if row and row["resume"] else before

    def _works(self, account_id: int) -> None:
        """The driver reached its goal, so the account is signed in, whatever an earlier check said."""
        if self.db.run("UPDATE accounts SET status='connected', status_note='' WHERE id=? AND (status<>'connected' OR status_note<>'')", account_id):
            self.bus.send("accounts")

    def _interrupted(self, target_id: int, back_to: str) -> None:
        row = self.db.one("SELECT committed_at, resume FROM targets WHERE id=?", target_id)
        if row and row["committed_at"] and not row["resume"]:
            self._finish(target_id, "uncertain", error="Stopped while this post was being sent", hint="Look at the account before you post it again.")
        else:
            self.db.update("targets", target_id, status=back_to, resume="")

    def explain(self, what: str, account: dict, error: Exception) -> tuple[str, str]:
        """What to tell the user: (message, hint). An account that needs them is marked."""
        hint = getattr(error, "hint", "")
        message = str(error).strip() or ("this took too long" if isinstance(error, TimeoutError) else type(error).__name__)
        known = isinstance(error, (DriverError, MediaError, BrowserError, PhoneError))
        if not known:
            LOG.error("%s failed: %s", what, self.vault.hide("".join(traceback.format_exception(error)), account["secrets"]))
            message = self.vault.hide(message.splitlines()[0], account["secrets"])[:300]
            if type(error) is not RuntimeError:  # drivers raise that one with a sentence for the user
                message = f"{type(error).__name__}: {message}"
        if isinstance(error, (NeedsLogin, NeedsHuman)):
            self.db.update("accounts", account["id"], status="needs_login", status_note=message)
            self.bus.send("accounts")
            driver = DRIVERS.get(account["platform"])
            by_key = driver is not None and driver.platform.method == "token"
            hint = hint or (
                "Enter a new key in the settings of this account, then try again." if by_key
                else "Open the account, finish what the page asks for, then try again."
            )
        return message, hint

    def _failed(self, target_id: int, account: dict, error: Exception, mode: str, before: str, attempts: int) -> None:
        shot = getattr(error, "shot", "")
        message, hint = self.explain(f"target {target_id}", account, error)
        if mode != "auto":
            self.db.update("targets", target_id, status=self._resume(target_id, before), resume="", error=message, hint=hint, shot=shot)
            self.log(target_id, message, "error", shot)
            self._changed(target_id)
            return
        committed = self.db.one("SELECT committed_at FROM targets WHERE id=?", target_id)["committed_at"]
        if committed and not isinstance(error, Rejected):
            self._finish(
                target_id, "uncertain", error=message, shot=shot,
                hint="The post may already be online. Look at the account, then mark it as posted or try again.",
            )
            return
        if committed:  # the driver is certain that the platform refused it
            self.db.update("targets", target_id, committed_at=None)
        retry = getattr(error, "retry", not isinstance(error, MediaError))
        if retry and attempts < MAX_ATTEMPTS:
            pause = timedelta(minutes=RETRY_MINUTES[min(attempts, len(RETRY_MINUTES)) - 1], seconds=random.randint(0, 45))
            self.db.update("targets", target_id, status="queued", due_at=clock.iso(clock.now() + pause), error=message, hint=hint, shot=shot)
            self.log(target_id, f"{message} (next try in about {int(pause.total_seconds() // 60)} minutes)", "warning", shot)
            self._changed(target_id)
            return
        self._finish(target_id, "failed", error=message, hint=hint, shot=shot)

    # ------------------------------------------------------------ notifications

    def tell(self, text: str) -> None:
        """Something that is not about one post."""
        if self.setting("notify_url") and self.setting("notify_on") != "never":
            task = asyncio.get_running_loop().create_task(send_notification(self.setting("notify_url"), tr(text, self.language())))
            self._notices.add(task)
            task.add_done_callback(self._notices.discard)

    def language(self) -> str:
        """For everything that nobody has asked for right now."""
        return self.setting("language") or self.db.setting("seen_language", "en")

    def _notify_soon(self, target_id: int, status: str, url: str, error: str) -> None:
        wanted = self.setting("notify_on")
        address = self.setting("notify_url")
        if not address or wanted == "never" or (wanted == "problems" and status == "done"):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        row = self.db.one(
            "SELECT p.title, p.text, a.label, a.platform FROM targets t JOIN posts p ON p.id=t.post_id"
            " JOIN accounts a ON a.id=t.account_id WHERE t.id=?", target_id,
        )
        name = ((row["title"] or row["text"]).strip() or "Post").splitlines()[0][:80]
        words = {
            "done": "is online", "waiting": "waits for you: Castwerk fills it in, you press the button", "failed": "failed",
            "uncertain": "needs a look: it may be online", "missed": "was missed",
        }
        text = f"{name} → {row['label']} ({row['platform']}) {words.get(status, status)}"
        text += f"\n{error}" if error else f"\n{url}" if url else ""
        task = loop.create_task(send_notification(address, tr(text, self.language())))
        self._notices.add(task)
        task.add_done_callback(self._notices.discard)


def _loads(value: str | dict | None) -> dict:
    return value if isinstance(value, dict) else json.loads(value or "{}")


async def send_notification(address: str, text: str) -> str:
    """Send to a Discord webhook, an ntfy topic or any URL that takes a plain text POST. Returns an error or ''."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            if "discord.com/api/webhooks/" in address or "discordapp.com/api/webhooks/" in address:
                reply = await client.post(address, json={"content": text[:1900], "allowed_mentions": {"parse": []}})
            else:
                reply = await client.post(address, content=text.encode(), headers={"Title": "Castwerk", "Content-Type": "text/plain; charset=utf-8"})
        return "" if reply.is_success else f"the address answered with {reply.status_code}"
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as error:
        LOG.warning("notification failed: %s", type(error).__name__)
        return f"could not be reached ({type(error).__name__})"


def shot_path(config: Config, name: str) -> Path:
    return config.shots_dir / Path(name).name
