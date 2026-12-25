"""The scheduler against a real database, with a fake platform and a clock that the test moves."""

import asyncio
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import httpx
import pypdfium2 as pdfium
import pytest
from pdfs import PLAIN

from castwerk import clock, publisher
from castwerk import db as db_module
from castwerk.db import Database
from castwerk.events import Bus
from castwerk.live import Watcher
from castwerk.media import MIMES, MediaRule, Pipeline, probe
from castwerk.platforms import DRIVERS
from castwerk.platforms.base import (
    Driver,
    DriverError,
    Job,
    NeedsHuman,
    NeedsLogin,
    Option,
    PageChanged,
    Platform,
    PostType,
    Rejected,
    Result,
    StopBeforeSending,
)
from castwerk.publisher import MAX_ATTEMPTS, Publisher, send_notification
from castwerk.vault import Vault

START = datetime(2027, 3, 26, 17, 0, tzinfo=timezone.utc)  # Friday, 18:00 in Berlin, two days before summer time


class Station:
    def __init__(self, config) -> None:
        self.config, self.time = config, START
        self.db, self.vault, self.used = Database(config.db_path), Vault(config.data_dir), set()
        self.calls: list = []  # every Job the fake platform got
        self.behave = self.succeed
        self.boot()
        self.db.insert("brands", name="Brand", created_at="now")

    def boot(self) -> None:
        """What a restart does: a new publisher on the same database."""
        self.publisher = Publisher(self.config, self.db, Bus(), self.vault, self, Pipeline(self.config), None)

    # Stands in for the browsers of the accounts.
    def in_use(self, account_id: int) -> bool:
        return account_id in self.used

    async def publish(self, job):
        self.calls.append(job)
        return await self.behave(job)

    @staticmethod
    async def succeed(job):
        job.commit()
        return Result("https://fake.example/1")

    def account(self, platform: str = "fake", **values) -> int:
        return self.db.insert("accounts", brand_id=1, platform=platform, label=f"{platform} account", created_at="now", **values)

    def post(self, *accounts: int, due: datetime | None = None, post_type: str = "post", options: dict | None = None, status: str = "queued", **values) -> int:
        """Plan a post for some accounts. Returns the id of the first target."""
        due = clock.iso(due or self.time)
        values = {"text": "Hello", "timezone": "Europe/Berlin", "status": "scheduled", **values}
        post = self.db.insert("posts", brand_id=1, scheduled_at=due, created_at="now", updated_at="now", **values)
        return [
            self.db.insert("targets", post_id=post, account_id=account, post_type=post_type, options=options or {}, status=status, due_at=due)
            for account in accounts
        ][0]

    def target(self, target_id: int) -> dict:
        return self.db.one("SELECT * FROM targets WHERE id=?", target_id)

    def posts(self) -> list[dict]:
        return self.db.all("SELECT * FROM posts ORDER BY id")

    async def tick(self, **later) -> None:
        """Move the clock, let the scheduler look once and wait until its jobs are done."""
        self.time += timedelta(**later)
        self.publisher.tick()
        await self.idle()

    async def idle(self) -> None:
        while self.publisher._running:
            await asyncio.sleep(0)
            await asyncio.wait([*self.publisher._running.values()] or [asyncio.create_task(asyncio.sleep(0))])

    async def until(self, condition) -> None:
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.sleep(0.005)

    def log(self, target_id: int) -> str:
        return "\n".join(row["message"] for row in self.db.all("SELECT message FROM log WHERE target_id=? ORDER BY id", target_id))


@pytest.fixture
def station(config, monkeypatch):
    station = Station(config)
    monkeypatch.setattr(clock, "now", lambda: station.time)
    platform = Platform(
        key="fake", name="Fake", color="#000000", method="token", risk="low", risk_note="", daily_limit=0, min_gap_minutes=0,
        types=(
            PostType("post", "Post", MediaRule(max_count=3, max_width=320), max_text=500),
            PostType("hand", "By hand", MediaRule(), default_mode="assist"),
            PostType("document", "Document", MediaRule(kinds=("image", "document"), max_count=5, alike=True, bind=True)),
        ),
    )
    monkeypatch.setitem(DRIVERS, "fake", Driver(platform, station.publish))
    yield station
    station.db.close()


def fail(error: Exception, committed: bool = False):
    async def behave(job):
        if committed:
            job.commit()
        raise error

    return behave


# ---------------------------------------------------------------- a normal post


async def test_a_post_goes_out(station):
    account = station.account(options={"tone": "loud", "thread": "from account", "empty": ""}, secrets=station.vault.seal({"token": "s3cret"}))
    target = station.post(account, title="T", link="https://a.example", options={"thread": "from post", "text": "Only here", "tone": ""})
    await station.tick()
    row, job = station.target(target), station.calls[0]
    assert (row["status"], row["url"], row["attempts"], row["error"]) == ("done", "https://fake.example/1", 1, "")
    assert row["committed_at"] == row["finished_at"] == clock.iso(START)
    assert (job.text, job.title, job.link, job.mode, job.secrets) == ("Only here", "T", "https://a.example", "auto", {"token": "s3cret"})
    assert job.options["tone"] == "loud" and job.options["thread"] == "from post"
    assert station.db.one("SELECT status FROM accounts")["status"] == "connected"
    await station.tick(days=1)
    assert len(station.calls) == 1


async def test_an_empty_text_for_one_account_stays_empty(station):
    station.post(station.account(), options={"text": ""})
    await station.tick()
    assert station.calls[0].text == ""


async def test_nothing_goes_out_early(station):
    target = station.post(station.account(), due=START + timedelta(minutes=10))
    await station.tick(minutes=9, seconds=59)
    assert not station.calls
    await station.tick(seconds=1)
    assert station.target(target)["status"] == "done"


async def test_warnings_are_kept(station):
    async def behave(job):
        job.commit()
        return Result(warnings=["The first comment is missing."])

    station.behave = behave
    target = station.post(station.account())
    await station.tick()
    assert station.target(target)["status"] == "done" and "first comment" in station.target(target)["hint"] and "first comment" in station.log(target)


async def test_media_is_fitted_for_the_platform(station, samples):
    raw = (samples / "wide.jpg").read_bytes()
    (station.config.media_dir / "a.jpg").write_bytes(raw)
    media = station.db.insert("media", name="a.jpg", file="a.jpg", kind="image", mime="image/jpeg", width=1280, height=720, sha256="x", created_at="now")
    station.post(station.account(), media=[media], options={"alt": {str(media): "A test picture"}})
    await station.tick()
    file = station.calls[0].files[0]
    assert file.kind == "image" and file.alt == "A test picture" and file.path.parent == station.config.cache_dir


async def test_a_deleted_file_is_not_tried_again(station):
    target = station.post(station.account(), media=[77])
    await station.tick()
    assert station.target(target)["status"] == "failed" and "deleted" in station.target(target)["error"] and not station.calls


# ---------------------------------------------------------------- never twice


@pytest.mark.parametrize("error", [RuntimeError("the tab crashed"), DriverError("no answer"), PageChanged("no toast"), NeedsLogin("signed out"), TimeoutError()])
async def test_a_crash_after_commit_is_uncertain_and_never_tried_again(station, error):
    station.behave = fail(error, committed=True)
    target = station.post(station.account())
    await station.tick()
    row = station.target(target)
    assert row["status"] == "uncertain" and row["committed_at"] and "may already be online" in row["hint"]
    for _ in range(3):
        station.boot()
        station.publisher.recover()
        await station.tick(minutes=40)
    assert len(station.calls) == 1 and station.target(target)["status"] == "uncertain"


async def test_a_failure_before_commit_is_tried_again_with_growing_pauses(station):
    station.behave = fail(DriverError("the site is down"))
    target, started = station.post(station.account()), []
    for _minute in range(80):
        calls = len(station.calls)
        await station.tick(minutes=1)
        if len(station.calls) > calls:
            started.append(station.time)
    pauses = [(b - a).total_seconds() / 60 for a, b in zip(started, started[1:], strict=False)]
    assert len(started) == MAX_ATTEMPTS == 4
    assert all(wanted <= pause <= wanted + 2 for wanted, pause in zip((2, 10, 30), pauses, strict=True))
    assert (station.target(target)["status"], station.target(target)["error"], station.target(target)["committed_at"]) == ("failed", "the site is down", None)


async def test_the_second_try_can_succeed(station):
    station.behave = fail(ConnectionError("reset"))
    target = station.post(station.account())
    await station.tick()
    assert station.target(target)["status"] == "queued" and "ConnectionError: reset" in station.target(target)["error"]
    station.behave = station.succeed
    await station.tick(minutes=3)
    assert (station.target(target)["status"], station.target(target)["error"], station.target(target)["attempts"]) == ("done", "", 2)


@pytest.mark.parametrize("error", [NeedsLogin("signed out"), NeedsHuman("captcha"), PageChanged("no button"), Rejected("too long")])
async def test_errors_that_a_second_try_cannot_fix(station, error):
    station.behave = fail(error)
    account = station.account(status="connected")
    target = station.post(account)
    await station.tick()
    await station.tick(hours=1)
    assert len(station.calls) == 1 and station.target(target)["status"] == "failed" and station.target(target)["error"] == str(error)
    shown = ("needs_login", str(error)) if isinstance(error, (NeedsLogin, NeedsHuman)) else ("connected", "")
    assert tuple(station.db.one("SELECT status, status_note FROM accounts").values()) == shown


async def test_a_clear_no_after_commit_is_a_normal_failure(station):
    station.behave = fail(Rejected("you already said that"), committed=True)
    account = station.account(options={"daily_limit": 1})
    target = station.post(account)
    await station.tick()
    row = station.target(target)
    assert (row["status"], row["committed_at"], row["error"]) == ("failed", None, "you already said that")
    station.behave = station.succeed
    second = station.post(account)
    await station.tick()
    assert station.target(second)["status"] == "done"  # what was refused does not count for the daily limit


async def test_commit_can_be_taken_back(station):
    async def behave(job):
        job.commit()
        job.uncommit()
        raise DriverError("no connection")

    station.behave = behave
    target = station.post(station.account())
    await station.tick()
    assert station.target(target)["status"] == "queued" and station.target(target)["committed_at"] is None


async def test_a_job_that_hangs(station, monkeypatch):
    monkeypatch.setattr(publisher, "JOB_TIMEOUT", 0.02)
    monkeypatch.setattr(Job, "patience", 0)

    async def hang(job):
        if job.text == "sent":
            job.commit()
        await asyncio.sleep(60)

    station.behave = hang
    before, after = station.post(station.account()), station.post(station.account(), text="sent")
    await station.tick()
    assert station.target(before)["status"] == "queued" and "took too long" in station.target(before)["error"]
    assert station.target(after)["status"] == "uncertain"


# ---------------------------------------------------------------- restarts


async def killed_while(station, target: int, mode: str = "auto", commit: bool = False) -> None:
    """The power goes out in the middle of a job: nothing gets cleaned up."""
    reached = asyncio.Event()

    async def behave(job):
        if commit:
            job.commit()
        reached.set()
        await asyncio.sleep(60)

    station.behave = behave
    old = station.publisher
    if mode == "auto":
        old.tick()
    else:
        old.start_by_hand(target, mode)
    await reached.wait()
    frozen = station.target(target)
    await old.stop()
    station.db.update("targets", target, **{key: value for key, value in frozen.items() if key != "id"})
    station.behave = station.succeed
    station.calls.clear()
    station.boot()
    station.publisher.recover()


async def test_power_cut_before_commit(station):
    target = station.post(station.account())
    await killed_while(station, target)
    assert station.target(target)["status"] == "queued"
    await station.tick(minutes=1)
    assert station.target(target)["status"] == "done" and station.target(target)["attempts"] == 2


async def test_power_cut_after_commit(station):
    target = station.post(station.account())
    await killed_while(station, target, commit=True)
    assert station.target(target)["status"] == "uncertain"
    await station.tick(minutes=1)
    assert not station.calls


async def test_power_cut_for_weeks(station):
    target = station.post(station.account())
    await killed_while(station, target)
    await station.tick(days=20)
    assert station.target(target)["status"] == "missed" and not station.calls


async def test_a_post_that_kills_the_server_every_time(station):
    target = station.post(station.account())
    for _ in range(MAX_ATTEMPTS):
        await killed_while(station, target)
    assert station.target(target)["status"] == "failed"


@pytest.mark.parametrize("mode", ["rehearse", "assist"])
@pytest.mark.parametrize("status", ["draft", "failed", "missed", "cancelled", "waiting", "done", "uncertain"])
async def test_power_cut_during_a_rehearsal_never_publishes(station, mode, status):
    target = station.post(station.account(), status=status)
    station.db.update("targets", target, attempts=2, committed_at=clock.iso(START) if status in ("done", "uncertain") else None)
    before = station.target(target)
    await killed_while(station, target, mode)
    assert station.target(target)["status"] == status and station.target(target)["committed_at"] == before["committed_at"]
    await station.tick(minutes=1)
    assert not station.calls and station.target(target)["status"] == status


# ---------------------------------------------------------------- a clean stop


@pytest.mark.parametrize(("mode", "commit", "status"), [
    ("auto", False, "queued"), ("auto", True, "uncertain"), ("rehearse", False, "failed"), ("assist", False, "failed"),
])
async def test_stop_while_publishing(station, mode, commit, status):
    target, reached = station.post(station.account(), status="queued" if mode == "auto" else "failed"), asyncio.Event()

    async def behave(job):
        if commit:
            job.commit()
        reached.set()
        await asyncio.sleep(60)

    station.behave = behave
    if mode == "auto":
        station.publisher.tick()
    else:
        station.publisher.start_by_hand(target, mode)
    await reached.wait()
    assert station.target(target)["status"] == "running"
    await station.publisher.stop()
    assert station.target(target)["status"] == status and not station.publisher._running and not station.publisher._busy_accounts


async def test_stop_before_a_job_has_begun(station):
    target = station.post(station.account())
    station.publisher.tick()
    await station.publisher.stop()
    assert station.target(target)["status"] == "queued" and station.target(target)["attempts"] == 0 and not station.calls


# ---------------------------------------------------------------- too late


async def test_missed_after_the_grace_period(station):
    account = station.account()
    late, ok = station.post(account, due=START - timedelta(minutes=91)), station.post(account, due=START - timedelta(minutes=89))
    await station.tick()
    await station.tick()
    assert station.target(late)["status"] == "missed" and station.target(ok)["status"] == "done"


async def test_a_second_try_is_not_made_weeks_later(station):
    station.behave = fail(DriverError("down"))
    target = station.post(station.account())
    await station.tick()
    station.behave = station.succeed
    await station.tick(days=21)
    assert station.target(target)["status"] == "missed" and len(station.calls) == 1


# ---------------------------------------------------------------- repeating posts


async def test_a_series_goes_on_by_itself(station):
    accounts = station.account(), station.account()
    station.post(*accounts, repeat="daily", repeat_day=26, title="Daily", options={"thread": "x"})
    await station.tick()
    for _ in range(4):
        await station.tick(days=1)
        await station.tick()
    posts = station.posts()
    assert len(posts) == 6 and [post["repeated"] for post in posts] == [1, 1, 1, 1, 1, 0]
    hours = {post["scheduled_at"][11:16] for post in posts[:2]}, {post["scheduled_at"][11:16] for post in posts[2:]}
    assert hours == ({"17:00"}, {"16:00"})  # always 18:00 in Berlin
    copies = station.db.all("SELECT * FROM targets WHERE post_id=?", posts[-1]["id"])
    assert [(c["account_id"], c["status"], c["options"], c["due_at"]) for c in copies] == [(a, "queued", {"thread": "x"}, posts[-1]["scheduled_at"]) for a in accounts]


@pytest.mark.parametrize("repeat", ["daily", "weekdays", "weekly", "biweekly", "monthly"])
async def test_one_follow_up_after_weeks_off(station, repeat):
    target = station.post(station.account(), repeat=repeat, repeat_day=26)
    station.time += timedelta(days=45)
    for _ in range(4):
        station.boot()
        station.publisher.recover()
        await station.tick()
    posts = station.posts()
    assert len(posts) == 2 and station.target(target)["status"] == "missed" and not station.calls
    assert clock.parse(posts[1]["scheduled_at"]) > station.time


async def test_a_series_ends(station):
    station.post(station.account(), repeat="daily", repeat_until=clock.iso(START + timedelta(days=2)))
    for _ in range(6):
        await station.tick()
        await station.tick(days=1)
    assert len(station.posts()) == 3 and station.posts()[-1]["repeat"] == ""


async def test_a_series_without_accounts_ends(station):
    account, other = station.account(), station.account()
    station.post(account, other, repeat="daily")
    station.db.run("DELETE FROM accounts WHERE id=?", account)
    await station.tick()
    assert [row["account_id"] for row in station.db.all("SELECT account_id FROM targets WHERE post_id=2")] == [other]
    station.db.run("DELETE FROM accounts")
    for _ in range(3):
        await station.tick(days=1)
    assert len(station.posts()) == 2


async def test_skipping_one_does_not_end_the_series(station):
    target = station.post(station.account(), repeat="daily", status="cancelled")
    await station.tick()
    assert station.target(target)["status"] == "cancelled" and not station.calls
    await station.tick(days=1)
    assert len(station.calls) == 1


async def test_drafts_do_not_repeat(station):
    station.post(station.account(), repeat="daily", status="draft")
    station.db.run("UPDATE posts SET status='draft'")
    await station.tick(days=2)
    assert len(station.posts()) == 1


# ---------------------------------------------------------------- the user finishes the post


@pytest.mark.parametrize("by", ["account", "type"])
async def test_assist_hands_over(station, by):
    account = station.account(options={"mode": "assist"} if by == "account" else {})
    target = station.post(account, post_type="post" if by == "account" else "hand")
    await station.tick()
    await station.tick(days=1)
    assert station.target(target)["status"] == "waiting" and not station.calls and station.target(target)["committed_at"] is None


@pytest.mark.parametrize(("account", "post", "status"), [
    ("auto", "", "done"), ("", "auto", "done"), ("assist", "auto", "done"), ("auto", "assist", "waiting"), ("", "", "waiting"),
])
async def test_the_post_decides_before_the_account_and_the_type(station, account, post, status):
    target = station.post(station.account(options={"mode": account}), post_type="hand", options={"mode": post})
    await station.tick()
    assert station.target(target)["status"] == status and len(station.calls) == (status == "done")


async def test_fill_in_waits_for_the_user(station):
    target = station.post(station.account(options={"mode": "assist"}))
    await station.tick()
    station.publisher.start_by_hand(target, "assist")
    await station.idle()
    row = station.target(target)
    assert (row["status"], row["committed_at"], row["resume"], row["attempts"]) == ("waiting", None, "", 0)
    assert station.calls[0].mode == "assist"


# ---------------------------------------------------------------- rehearsal


@pytest.mark.parametrize("status", ["draft", "queued", "waiting", "done", "failed", "uncertain", "missed", "cancelled"])
async def test_rehearsal_changes_nothing(station, status):
    target = station.post(station.account(), status=status, due=START + timedelta(days=1))
    station.db.update("targets", target, url="https://old.example", attempts=1)
    station.publisher.start_by_hand(target, "rehearse")
    await station.idle()
    row = station.target(target)
    assert (row["status"], row["committed_at"], row["resume"], row["attempts"], row["url"]) == (status, None, "", 1, "https://old.example")
    assert "Rehearsal passed" in station.log(target)


async def test_a_failed_rehearsal_says_why(station):
    station.behave = fail(NeedsLogin("signed out"))
    target = station.post(station.account(), status="draft")
    station.publisher.start_by_hand(target, "rehearse")
    await station.idle()
    assert (station.target(target)["status"], station.target(target)["error"]) == ("draft", "signed out")
    assert station.db.one("SELECT status FROM accounts")["status"] == "needs_login"


async def test_a_driver_that_forgets_to_stop_is_noticed(station):
    async def behave(_job):
        return Result("https://fake.example/oops")

    station.behave = behave
    target = station.post(station.account(), status="draft")
    station.publisher.start_by_hand(target, "rehearse")
    await station.idle()
    assert station.target(target)["status"] == "uncertain" and station.target(target)["url"]


async def test_no_rehearsal_while_the_account_is_busy(station):
    account = station.account()
    target, other = station.post(account), station.post(account, status="draft")
    station.publisher.tick()
    with pytest.raises(RuntimeError, match="busy"):
        station.publisher.start_by_hand(other, "rehearse")
    await station.idle()
    assert station.target(target)["status"] == "done"


# ---------------------------------------------------------------- holding back


async def test_pause(station):
    target = station.post(station.account(), repeat="daily")
    station.db.set_setting("pause", True)
    await station.tick(minutes=5)
    assert station.target(target)["status"] == "queued" and len(station.posts()) == 2  # the series is still planned
    station.db.set_setting("pause", False)
    await station.tick()
    assert station.target(target)["status"] == "done"


async def test_the_window_of_the_account_is_open(station):
    account = station.account()
    target = station.post(account)
    station.used.add(account)
    await station.tick()
    assert station.target(target)["status"] == "queued"
    station.used.clear()
    await station.tick()
    assert station.target(target)["status"] == "done"


async def test_daily_limit(station):
    account, other = station.account(options={"daily_limit": 2}), station.account()
    targets = [station.post(account) for _ in range(5)]
    free = [station.post(other) for _ in range(3)]
    for _ in range(8):
        await station.tick(minutes=1)
    assert [station.target(t)["status"] for t in targets] == ["done", "done", "queued", "queued", "queued"]
    assert all(station.target(t)["status"] == "done" for t in free)
    assert "2027-03-27 18:0" in station.log(targets[2])  # in the time zone of the user
    for _ in range(50 * 4):
        await station.tick(minutes=15)
    assert all(station.target(t)["status"] == "done" for t in targets)
    sent = sorted(clock.parse(station.target(t)["committed_at"]) for t in targets)
    assert all(b - a >= timedelta(hours=24) for a, b in zip(sent, sent[2:], strict=False))


async def test_minimum_gap(station):
    account = station.account(options={"min_gap_minutes": 15})
    targets = [station.post(account) for _ in range(3)]
    for _ in range(35):
        await station.tick(minutes=1)
    sent = [clock.parse(station.target(t)["committed_at"]) for t in targets]
    assert [b - a for a, b in zip(sent, sent[1:], strict=False)] == [timedelta(minutes=15)] * 2


async def test_an_emptied_limit_means_the_limit_of_the_platform(station, monkeypatch):
    fake = DRIVERS["fake"]
    slow = Platform(**{**fake.platform.__dict__, "daily_limit": 1, "min_gap_minutes": 30})
    monkeypatch.setitem(DRIVERS, "fake", Driver(slow, station.publish))
    account = station.account(options={"daily_limit": "", "min_gap_minutes": None})
    station.post(account), station.post(account)
    await station.tick()
    await station.tick(minutes=20)
    assert len(station.calls) == 1


# ---------------------------------------------------------------- side by side


async def test_one_job_per_account_but_two_accounts_at_once(station):
    first, second = station.account(), station.account()
    for account in (first, second, first, second, first):
        station.post(account)
    active, peak, both = {first: 0, second: 0}, 0, asyncio.Event()

    async def behave(job):
        nonlocal peak
        number = job.account["id"]
        active[number] += 1
        peak = max(peak, active[number])
        if all(active.values()):
            both.set()
        await asyncio.wait_for(both.wait(), 5)  # would hang if the accounts had to queue up
        station.publisher.tick()  # the scheduler looks again in the middle of the job
        await asyncio.sleep(0.005)
        active[number] -= 1
        job.commit()

    station.behave = behave
    for _ in range(4):
        await station.tick()
    assert peak == 1 and len(station.calls) == 5
    assert {row["status"] for row in station.db.all("SELECT status FROM targets")} == {"done"}


async def test_only_as_many_browsers_as_allowed(station, monkeypatch):
    browser = Platform(**{**DRIVERS["fake"].platform.__dict__, "method": "browser"})
    monkeypatch.setitem(DRIVERS, "fake", Driver(browser, station.publish))
    active = peak = 0

    async def behave(job):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        job.commit()

    station.behave = behave
    for _ in range(5):
        station.post(station.account())
    await station.tick()
    assert peak == station.config.max_browsers == 2 and len(station.calls) == 5


# ---------------------------------------------------------------- changed at the last moment


@pytest.mark.parametrize("change", ["delete", "edit", "cancel", "move", "account"])
async def test_changed_between_the_decision_and_the_start(station, change):
    """SQLite gives the number of a deleted row to the next one, so an edited post can take the place of the old one."""
    account = station.account()
    target = station.post(account)
    station.publisher.tick()
    later = clock.iso(START + timedelta(days=1))
    if change == "account":
        station.db.run("DELETE FROM accounts")
    elif change == "cancel":
        station.db.update("targets", target, status="cancelled")
    elif change == "move":
        station.db.update("targets", target, due_at=later)
    else:
        station.db.run("DELETE FROM targets")
        if change == "edit":
            assert station.db.insert("targets", post_id=1, account_id=account, post_type="post", status="queued", due_at=later) == target
    await station.idle()
    assert not station.calls and not station.publisher._busy_accounts
    if change == "edit":
        assert station.target(target)["status"] == "queued" and station.target(target)["attempts"] == 0


# ---------------------------------------------------------------- one bad post does not stop the others


@pytest.mark.parametrize("broken", [
    {"platform": "gone"}, {"options": {"min_gap_minutes": "many"}}, {"options": {"daily_limit": [1]}}, {"secrets": "gAAAAbroken"}, {"options": {"alt": [1], "media": 5}},
])
async def test_a_broken_account(station, broken):
    bad = station.post(station.account(**broken), repeat="daily")
    good = station.post(station.account(), due=START + timedelta(seconds=1))
    await station.tick(seconds=1)
    assert station.target(good)["status"] == "done" and station.target(bad)["status"] in ("queued", "failed")


async def test_a_broken_series(station):
    bad = station.post(station.account(), repeat="daily", timezone="Mars/Base")
    good = station.post(station.account(), repeat="daily")
    await station.tick()
    assert station.target(good)["status"] == station.target(bad)["status"] == "done" and len(station.posts()) == 3


async def test_the_loop_survives_and_wakes_up_from_any_thread(station, monkeypatch):
    target = station.post(station.account(), due=START + timedelta(minutes=1))
    monkeypatch.setattr(station.publisher, "recover", lambda: 1 / 0)
    station.publisher.wake()  # before the loop runs: nothing to do
    callers, wake_up = [], station.publisher._wake.set
    monkeypatch.setattr(station.publisher._wake, "set", lambda: (callers.append(threading.get_ident()), wake_up()))
    loop = asyncio.create_task(station.publisher.run())
    try:
        await asyncio.sleep(0.02)
        assert not station.calls
        station.time += timedelta(minutes=2)
        thread = threading.Thread(target=station.publisher.wake)
        thread.start()
        await station.until(lambda: station.target(target)["status"] == "done")  # far less than the 10 seconds between two looks
        thread.join()
        assert set(callers) == {threading.get_ident()}  # asyncio events belong to the thread of the loop
    finally:
        loop.cancel()


async def test_events_from_any_thread(monkeypatch):
    bus, callers = Bus(), []
    put = bus._put
    monkeypatch.setattr(bus, "_put", lambda *event: (callers.append(threading.get_ident()), put(*event)))
    queue = bus.subscribe()
    await asyncio.to_thread(bus.send, "posts", post=1)
    assert await asyncio.wait_for(queue.get(), 2) == {"kind": "posts", "post": 1}
    assert callers == [threading.get_ident()]


def test_events_after_the_end():
    bus = Bus()

    async def subscribe():
        bus.subscribe()

    asyncio.run(subscribe())
    bus.send("posts")  # the loop is closed by now
    assert not bus._listeners


# ---------------------------------------------------------------- storage


def test_transactions(config):
    db = Database(config.db_path)
    with pytest.raises(KeyError), db.transaction():
        db.set_setting("a", 1)
        with db.transaction():
            db.set_setting("b", 2)
        raise KeyError
    assert db.setting("a") is None and db.setting("b") is None
    with pytest.raises(sqlite3.IntegrityError), db.transaction():
        db.run("PRAGMA defer_foreign_keys=ON")
        db.insert("snippets", brand_id=99, name="n", text="t")  # only COMMIT notices, like a disk that is full
    with db.transaction():
        db.set_setting("c", 3)
    assert db.setting("c") == 3 and not db.all("SELECT * FROM snippets")
    db.close()


def test_an_older_database_is_updated(config, monkeypatch):
    monkeypatch.setattr(db_module, "SCHEMA", db_module.SCHEMA[:1])
    old = Database(config.db_path)
    old.set_setting("password", "kept")
    old.close()
    monkeypatch.undo()
    new = Database(config.db_path)
    assert new.setting("password") == "kept" and new.all("SELECT resume FROM targets") == []
    new.run("PRAGMA user_version=99")
    new.close()
    with pytest.raises(RuntimeError, match="newer"):
        Database(config.db_path)


# ---------------------------------------------------------------- notifications


@pytest.fixture
def mailbox(monkeypatch):
    """Everything that would have gone over the network."""
    sent = []

    def answer(request):
        sent.append(request)
        return httpx.Response(500 if "broken" in str(request.url) else 200)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **more: real(transport=httpx.MockTransport(answer), **more))
    return sent


@pytest.mark.parametrize(("wanted", "expected"), [("problems", ["failed"]), ("all", ["done", "failed"]), ("never", [])])
async def test_who_gets_a_message(station, mailbox, wanted, expected):
    station.db.set_setting("notify_url", "https://ntfy.example/topic")
    station.db.set_setting("notify_on", wanted)
    station.post(station.account(), title="Good news")
    await station.tick()
    station.behave = fail(Rejected("too long"))
    station.post(station.account(), text="\n  Second line\nthird")
    await station.tick()
    await station.publisher.stop()  # waits for the messages
    texts = [request.content.decode() for request in mailbox]
    assert ["done" if "is online" in text else "failed" for text in texts] == expected
    if wanted == "all":
        assert texts == ["Good news → fake account (fake) is online\nhttps://fake.example/1", "Second line → fake account (fake) failed\ntoo long"]


@pytest.mark.parametrize("text", ["", " \n ", "\u2028"])
async def test_a_post_without_words_can_be_announced(station, mailbox, text):
    station.db.set_setting("notify_url", "https://discord.com/api/webhooks/1/x")
    target = station.post(station.account(options={"mode": "assist"}), text=text)
    await station.tick()
    await station.publisher.stop()
    assert station.target(target)["status"] == "waiting" and b"Post \\u2192" in mailbox[0].content or "Post →" in mailbox[0].content.decode()


@pytest.mark.parametrize("address", ["https://[::1", "https://broken.example", "https://\udcff"])
async def test_a_useless_address_is_only_reported(mailbox, address):
    assert await send_notification(address, "Hello")


# ---------------------------------------------------------------- found in the review


async def test_a_post_that_waited_for_the_one_before_is_not_missed(station):
    """Two videos for one channel, and the first upload takes longer than a post may be late."""
    account, go_on = station.account(), asyncio.Event()

    async def slow(job):
        await go_on.wait()
        return await station.succeed(job)

    station.behave = slow
    first, second = station.post(account), station.post(account)
    station.publisher.tick()
    for _ in range(12):
        station.time += timedelta(minutes=10)
        station.publisher.tick()
    assert "post before it" in station.target(second)["hint"]
    go_on.set()
    await station.idle()
    await station.tick()
    assert [station.target(target)["status"] for target in (first, second)] == ["done", "done"]
    assert station.target(second)["hint"] == ""


async def test_it_says_why_a_post_waits(station):
    account = station.account(options={"min_gap_minutes": 30})
    station.post(account)
    await station.tick()
    target = station.post(account)
    await station.tick(minutes=1)
    row = station.target(target)
    assert row["due_at"] == clock.iso(START + timedelta(minutes=30)) and "limits" in row["hint"] and "18:30" in station.log(target)
    await station.tick(minutes=30)
    assert station.target(target)["status"] == "done" and station.target(target)["hint"] == ""


async def test_a_full_disk_neither_loops_nor_leaves_a_post_behind(station, monkeypatch):
    target, finish = station.post(station.account()), station.publisher._finish
    station.publisher._loop = asyncio.get_running_loop()

    def full(*_args, **_more):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(station.publisher, "_finish", full)
    monkeypatch.setattr(station.publisher, "_failed", full)
    await station.tick()
    await asyncio.sleep(0.01)
    assert station.target(target)["status"] == "running" and not station.publisher._wake.is_set()  # no second try at this very moment
    monkeypatch.setattr(station.publisher, "_finish", finish)
    station.publisher.recover()
    assert station.target(target)["status"] == "uncertain"


async def test_recover_leaves_running_jobs_alone(station):
    async def slow(job):
        station.publisher.recover()
        return await station.succeed(job)

    station.behave = slow
    target = station.post(station.account())
    await station.tick()
    assert station.target(target)["status"] == "done" and len(station.calls) == 1


async def test_no_files_for_one_account(station):
    station.post(station.account(), media=[77], options={"media": []})
    await station.tick()
    assert station.calls[0].files == []


async def test_a_post_cannot_replace_what_belongs_to_the_account(station, monkeypatch):
    """A post may come from a script with an API key, which must not reach another page than the one the owner chose."""
    kind = PostType("post", "Post", MediaRule(), max_text=500, options=(Option("visibility", "Visible for"),))
    platform = Platform(
        key="fake", name="Fake", color="#000000", method="token", risk="low", risk_note="", types=(kind,), min_gap_minutes=0,
        account_options=(Option("page", "Page"), Option("visibility", "Visible for")),
    )
    monkeypatch.setitem(DRIVERS, "fake", Driver(platform, station.publish))
    mine, none = station.account(options={"page": "/mine", "visibility": "public"}), station.account()
    for account in (mine, none):
        station.post(account, options={"page": "/messages", "visibility": "friends"})
    await station.tick()
    assert [(job.option("page"), job.option("visibility")) for job in station.calls] == [("/mine", "friends"), ("", "friends")]


async def test_files_are_converted_before_the_post_is_due(station, samples):
    (station.config.media_dir / "a.jpg").write_bytes((samples / "wide.jpg").read_bytes())
    media = station.db.insert("media", name="a.jpg", file="a.jpg", kind="image", mime="image/jpeg", width=1280, height=720, sha256="x", created_at="now")
    station.post(station.account(), media=[media], due=START + timedelta(hours=2))
    station.post(station.account(), media=[77], due=START + timedelta(hours=1))  # a file that is missing holds up nothing
    station.publisher._loop = asyncio.get_running_loop()
    station.publisher.tick()
    await station.publisher._warming
    [ready] = station.config.cache_dir.iterdir()
    assert not station.calls
    station.publisher._loop = None
    await station.tick(hours=2)
    assert station.calls[0].files[0].path == ready


async def test_pictures_or_a_pdf_arrive_as_one_document(station, samples):
    media = []
    for name in ("square.png", "wide.jpg", "slides.pdf"):
        content = PLAIN if name.endswith("pdf") else (samples / name).read_bytes()
        (station.config.media_dir / name).write_bytes(content)
        info = await probe(station.config.media_dir / name)
        media.append(station.db.insert(
            "media", name=name, file=name, kind=info["kind"], mime=MIMES[info["suffix"]], width=info["width"], height=info["height"], pages=info.get("pages", 0),
            size=len(content), sha256=name, created_at="now",
        ))
    station.post(station.account(), media=media[:2], post_type="document")
    station.post(station.account(), media=media[2:], post_type="document")
    await station.tick()
    sizes = []
    for job in station.calls:
        [file] = job.files
        assert file.kind == "document" and file.path.suffix == ".pdf"
        sizes.append([page.get_size() for page in pdfium.PdfDocument(file.path)])
    assert sorted(sizes) == [[(300, 400), (400, 300)], [(600, 600), (600, 600)]]  # the PDF as it is, and pages like the first picture


async def test_a_clip_for_now_does_not_wait_for_a_film_that_is_converted_early(station, monkeypatch):
    """Found in the second review: the early conversion held the only place, and everything due in the meantime came hours late."""
    go_on, asked = asyncio.Event(), []

    async def encode(source, item, rule, fit, target, early):
        asked.append((item["name"], early))
        async with station.publisher.pipeline._early if early else station.publisher.pipeline._videos:
            if item["name"] == "film":
                await go_on.wait()
        target.write_bytes(b"video")
        return target

    monkeypatch.setattr(station.publisher.pipeline, "_video", encode)
    ids = []
    for name in ("film", "clip", "later"):
        (station.config.media_dir / f"{name}.mkv").write_bytes(b"x")
        ids.append(station.db.insert(
            "media", name=name, file=f"{name}.mkv", kind="video", mime="video/x-matroska", width=720, height=1280, duration=9, sha256=name, created_at="now"))
    account = station.account()
    station.post(account, media=[ids[0]], due=START + timedelta(minutes=170))
    station.publisher._loop = asyncio.get_running_loop()
    station.publisher.tick()
    await station.until(lambda: asked == [("film", True)])
    clip = station.post(station.account(), media=[ids[1]])
    station.post(account, media=[ids[2]], due=START + timedelta(minutes=100))  # added while the film is converted
    await station.tick()
    assert station.target(clip)["status"] == "done" and asked[1] == ("clip", False)
    go_on.set()
    await station.publisher._warming
    assert asked[2:] == [("later", True)]


@pytest.mark.parametrize("ages", [(70, 60, 30), (60, 50, 40)])
async def test_posts_that_waited_go_out_in_their_order(station, ages):
    """Part 1, 2 and 3 for the same channel, after the server was off for a while."""
    account = station.account()
    for number, age in reversed(list(enumerate(ages, start=1))):  # also when they were written the other way round
        station.post(account, text=f"part {number}", due=START - timedelta(minutes=age))
    for _ in range(4):
        await station.tick()
    assert [job.text for job in station.calls] == ["part 1", "part 2", "part 3"]


@pytest.mark.parametrize("clean", [True, False])
async def test_a_restart_in_the_middle_of_a_long_video_is_not_missed(station, clean):
    started = asyncio.Event()

    async def slow(job):
        started.set()
        await asyncio.Event().wait()

    station.behave = slow
    target = station.post(station.account())
    station.publisher.tick()
    await started.wait()
    for _ in range(12):
        station.time += timedelta(minutes=10)
        station.publisher.tick()
    old = station.publisher
    if clean:
        await old.stop()
    station.boot()
    station.behave = station.succeed
    station.publisher.recover()
    await station.tick(seconds=10)
    assert station.target(target)["status"] == "done"
    await old.stop()


async def test_a_series_from_before_the_upgrade_keeps_its_time_too(station):
    first = datetime(2027, 3, 27, 1, 30, tzinfo=timezone.utc)
    station.time = first - timedelta(minutes=70)
    station.post(station.account(), due=first, repeat="daily")  # the upgrade leaves repeat_time empty
    for _ in range(3):
        await station.tick(days=1)
    berlin = [clock.parse(post["scheduled_at"]).astimezone(clock.zone("Europe/Berlin")) for post in station.posts()]
    assert [f"{at:%d %H:%M}" for at in berlin][:4] == ["27 02:30", "28 03:30", "29 02:30", "30 02:30"]


async def test_the_message_is_sent_although_the_log_cannot_be_written(station, monkeypatch):
    insert, told = station.db.insert, []

    def nearly_full(table, **values):
        if table == "log":
            raise sqlite3.OperationalError("database or disk is full")
        return insert(table, **values)

    monkeypatch.setattr(station.db, "insert", nearly_full)
    monkeypatch.setattr(station.publisher, "_notify_soon", lambda *args: told.append(args))
    station.behave = fail(RuntimeError("No answer"), committed=True)
    target = station.post(station.account())
    await station.tick()
    assert station.target(target)["status"] == "uncertain" and len(told) == 1


async def test_a_series_returns_to_its_time_after_the_night_without_it(station):
    first = datetime(2027, 3, 27, 1, 30, tzinfo=timezone.utc)  # 02:30 in Berlin, one day before summer time begins
    station.time = first - timedelta(minutes=70)
    station.post(station.account(), due=first, repeat="daily", repeat_time="02:30")
    for _ in range(3):
        await station.tick(days=1)
    berlin = [clock.parse(post["scheduled_at"]).astimezone(clock.zone("Europe/Berlin")) for post in station.posts()]
    assert [f"{at:%d %H:%M}" for at in berlin][:4] == ["27 02:30", "28 03:30", "29 02:30", "30 02:30"]


async def test_a_sentence_of_a_driver_is_shown_as_it_is(station):
    station.behave = fail(RuntimeError("Threads did not confirm the post"), committed=True)
    target = station.post(station.account())
    await station.tick()
    assert station.target(target)["error"] == "Threads did not confirm the post"


def test_the_number_of_a_deleted_file_is_not_given_out_again(config, monkeypatch):
    monkeypatch.setattr(db_module, "SCHEMA", db_module.SCHEMA[:3])
    old = Database(config.db_path)
    values = {"kind": "image", "mime": "image/jpeg", "sha256": "x", "created_at": "now"}
    kept = old.insert("media", name="a", file="a", width=3, has_audio=1, **values)
    old.close()
    monkeypatch.undo()
    db = Database(config.db_path)
    assert {key: db.one("SELECT * FROM media")[key] for key in ("id", "name", "width", "has_audio", "created_at")} == {
        "id": kept, "name": "a", "width": 3, "has_audio": 1, "created_at": "now",
    }
    second = db.insert("media", name="b", file="b", **values)
    db.run("DELETE FROM media")
    assert db.insert("media", name="c", file="c", **values) > second > kept
    db.close()


# ---------------------------------------------------------------- posts for a stream


async def on_air(station, *accounts, on_live="always") -> tuple[Watcher, int]:
    """A post that waits for the stream, and a watcher that hears of it."""
    target = station.post(*accounts, status="draft")
    station.db.update("posts", station.target(target)["post_id"], status="live", on_live=on_live, scheduled_at=None)
    return Watcher(station.db, Bus(), station.vault, station.publisher), target


async def start(station, watcher) -> None:
    watcher.announced({})
    station.time += timedelta(minutes=2)
    await watcher.look()


@pytest.mark.parametrize("on_live", ["once", "always"])
@pytest.mark.parametrize("passes", [True, False])
async def test_the_stream_starts_in_the_middle_of_a_rehearsal(station, on_live, passes):
    watcher, target = await on_air(station, station.account(), on_live=on_live)
    gate = asyncio.Event()

    async def slow(job):
        if job.mode != "rehearse":
            return await station.succeed(job)
        await gate.wait()
        raise StopBeforeSending if passes else DriverError("no button")

    station.behave = slow
    station.publisher.start_by_hand(target, "rehearse")
    await station.until(lambda: station.target(target)["status"] == "running")
    await start(station, watcher)
    gate.set()
    await station.idle()
    for _ in range(3):
        await station.tick(minutes=1)
    assert [job.mode for job in station.calls] == ["rehearse", "auto"]
    assert station.target(target)["status"] == ("done" if on_live == "once" else "draft")


async def test_limits_do_not_announce_a_stream_that_is_over(station):
    account = station.account(options={"daily_limit": 1, "min_gap_minutes": 0})
    before = station.post(account, due=station.time - timedelta(hours=2))
    station.db.update("targets", before, status="done", committed_at=clock.iso(station.time - timedelta(hours=2)))
    watcher, _ = await on_air(station, account)
    await start(station, watcher)
    await station.tick()
    last = station.db.one("SELECT * FROM targets ORDER BY id DESC LIMIT 1")
    assert last["status"] == "missed" and "limits" in last["error"] and not station.calls


async def test_a_pause_does_not_announce_a_stream_that_is_over(station):
    watcher, target = await on_air(station, station.account(), on_live="once")
    station.db.set_setting("pause", True)
    await start(station, watcher)
    station.time += timedelta(minutes=30)
    watcher.stopped()
    await station.tick(minutes=20)
    await watcher.look()
    station.db.set_setting("pause", False)
    await station.tick()
    assert station.target(target)["status"] == "missed" and "stream" in station.target(target)["error"] and not station.calls


async def test_a_break_does_not_drop_what_waits_for_a_limit(station):
    watcher, _ = await on_air(station, station.account(options={"min_gap_minutes": 30}))
    second = station.db.one("SELECT * FROM targets")
    station.db.insert("targets", post_id=second["post_id"], account_id=second["account_id"], post_type="hand", options={"mode": "auto"})
    await start(station, watcher)
    await station.tick()
    watcher.stopped()
    station.time += timedelta(minutes=5)
    watcher.announced({})
    for _ in range(8):
        await station.tick(minutes=5)
        await watcher.look()
    assert [row["status"] for row in station.db.all("SELECT status FROM targets ORDER BY id")] == ["draft", "draft", "done", "done"]


async def test_a_rehearsal_says_how_it_went(station):
    """Accounts with a key have no picture that could show it."""
    target = station.post(station.account(), status="draft")

    async def stop(_job):
        raise StopBeforeSending

    station.behave = stop
    station.publisher.start_by_hand(target, "rehearse")
    await station.idle()
    assert station.target(target)["status"] == "draft" and "Rehearsal passed" in station.target(target)["hint"]


async def test_a_key_that_is_not_valid_any_more_needs_a_new_one(station):
    account = station.db.one("SELECT * FROM accounts WHERE id=?", station.account("discord"))
    _, hint = station.publisher.explain("x", account, NeedsLogin("this webhook does not exist any more"))
    assert hint == "Enter a new key in the settings of this account, then try again."


@pytest.mark.parametrize("on_a_phone", [False, True])
async def test_what_is_filled_in_gives_way_to_the_next(station, monkeypatch, on_a_phone):
    """Two posts of one account wait. Whoever opens the window for the first must not press the button of the second."""
    from types import SimpleNamespace

    addresses = {}
    monkeypatch.setattr(station.publisher, "phone", SimpleNamespace(of=lambda number: SimpleNamespace(address=addresses.get(number, "shared"))))
    platform = "twitch" if on_a_phone else "web"
    accounts = [station.account(platform) for _ in range(3)]
    addresses[accounts[2]] = "another phone"
    kind = "story" if on_a_phone else "post"
    monkeypatch.setitem(DRIVERS, platform, Driver(DRIVERS["twitch"].platform if on_a_phone else Platform(
        key="web", name="Web", color="#000", method="browser", risk="low", risk_note="", types=(PostType("post", "Post", MediaRule()),),
    ), station.publish))
    first, second, third = (station.post(account, status="waiting", post_type=kind) for account in accounts)
    again = station.post(accounts[0], status="waiting", post_type=kind)
    station.db.run("UPDATE targets SET shot='x.jpg', hint='Everything is filled in'")

    async def stop(_job):
        raise StopBeforeSending

    station.behave = stop
    station.publisher.start_by_hand(again, "assist")
    await station.idle()
    shots = {number: station.target(number)["shot"] for number in (first, second, third)}
    assert shots == {first: "", second: "" if on_a_phone else "x.jpg", third: "x.jpg"}
    assert "let Castwerk fill it in" in station.target(first)["hint"] and station.target(again)["status"] == "waiting"

