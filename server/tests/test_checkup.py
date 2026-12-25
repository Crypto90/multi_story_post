"""The check-up with a fake platform and a clock that the test moves. Nothing leaves the machine."""

import asyncio
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from conftest import FakeBrowsers
from fastapi import FastAPI

from castwerk import checkup, clock
from castwerk.app import create_app
from castwerk.browser import BrowserBusy
from castwerk.checkup import Checkup
from castwerk.compose import check_target
from castwerk.db import Database
from castwerk.events import Bus
from castwerk.media import MediaRule, Pipeline, probe
from castwerk.platforms import DRIVERS, instagram
from castwerk.platforms.base import Driver, DriverError, NeedsHuman, NeedsLogin, Option, PageChanged, Platform, PostType, Result, answers_of
from castwerk.publisher import Publisher
from castwerk.vault import Vault

MONDAY = datetime(2027, 3, 22, 9, 0, tzinfo=timezone.utc)  # 10:00 in Berlin, in the week before summer time
TOKEN = "s3cret-token-123456"
ALL = {**DRIVERS}
KINDS = [(driver.platform.key, kind.key) for driver in ALL.values() for kind in driver.platform.types]


class Station:
    """Stands in for the browsers, too."""

    def __init__(self, config) -> None:
        self.config, self.time = config, MONDAY
        self.db, self.vault = Database(config.db_path), Vault(config.data_dir)
        self.used, self.sessions, self.stopped = set(), {}, []
        self.jobs: list = []
        self.active = self.most = 0
        self.behave = self.rehearse
        self.boot()
        self.db.insert("brands", name="Brand", created_at="now")

    def boot(self) -> None:
        self.bus = Bus()
        self.publisher = Publisher(self.config, self.db, self.bus, self.vault, self, Pipeline(self.config), None)
        self.checkup = Checkup(self.publisher)

    def in_use(self, account_id: int) -> bool:
        return account_id in self.used

    async def stop(self, account_id: int) -> None:
        self.stopped.append(account_id)

    async def publish(self, job):
        self.jobs.append(job)
        self.active += 1
        self.most = max(self.most, self.active)
        try:
            await asyncio.sleep(0)
            return await self.behave(job)
        finally:
            self.active -= 1

    @staticmethod
    async def rehearse(job):
        job.commit()
        return Result("https://fake.example/1")

    def account(self, platform: str = "fake", status: str = "connected", **values) -> int:
        values = {"secrets": self.vault.seal({"token": TOKEN}), **values}
        return self.db.insert("accounts", brand_id=1, platform=platform, label=f"My {platform}", status=status, created_at="now", **values)

    def post(self, account: int, minutes: float = 0, status: str = "queued", post_type: str = "post", options: dict | None = None, **values) -> int:
        due = clock.iso(self.time + timedelta(minutes=minutes))
        post = self.db.insert("posts", brand_id=1, text="Hello", timezone="UTC", status="scheduled", scheduled_at=due, created_at="now", updated_at="now")
        return self.db.insert("targets", post_id=post, account_id=account, post_type=post_type, options=options or {}, status=status, due_at=due, **values)

    async def all(self, **what) -> None:
        self.checkup.start(**what)
        await self.finish()

    async def finish(self) -> None:
        async with asyncio.timeout(20):
            await self.checkup._work()

    async def until(self, condition) -> None:
        async with asyncio.timeout(10):
            while not condition():
                await asyncio.sleep(0.005)

    def check(self, account: int, post_type: str = "post") -> dict | None:
        return self.db.one("SELECT * FROM checks WHERE account_id=? AND post_type=?", account, post_type)

    def results(self, account: int) -> dict[str, str]:
        return {row["post_type"]: row["status"] for row in self.db.all("SELECT * FROM checks WHERE account_id=? ORDER BY id", account)}


@pytest.fixture
def station(config, monkeypatch):
    station = Station(config)
    monkeypatch.setattr(clock, "now", lambda: station.time)
    monkeypatch.setattr(checkup, "LOOK", 0.01)
    common = {"color": "#000000", "risk": "low", "risk_note": "", "daily_limit": 0, "min_gap_minutes": 0}
    small = MediaRule(max_count=0)
    types = (
        PostType("post", "Post", small, max_text=500, options=(Option("tone", "Tone"),)),
        PostType("poll", "Poll", small, max_text=100, needs_text=True, options=(answers_of(4, 20),)),
    )
    for key, method in (("fake", "token"), ("web", "browser")):
        monkeypatch.setitem(DRIVERS, key, Driver(Platform(key=key, name=key.title(), method=method, types=types, **common), station.publish))
    odd = (
        PostType("post", "Post", small, max_text=500),
        PostType("clip", "Clip", small, leaves="a draft in the studio", options=(
            Option("visibility", "Visibility", default="public", choices=(("public", "Public"), ("private", "Private"))),
        )),
        PostType("story", "Story", small, method="phone"),
    )
    monkeypatch.setitem(DRIVERS, "odd", Driver(Platform(key="odd", name="Odd", method="browser", types=odd, **common), station.publish))
    yield station
    station.db.close()


# ---------------------------------------------------------------- a check never publishes


async def test_everything_is_rehearsed_and_nothing_is_published(station):
    first, second = station.account(), station.account("web", options={"tone": "loud"})
    await station.all()
    assert station.results(first) == station.results(second) == {"post": "passed", "poll": "passed"}
    row, job = station.check(first), station.jobs[0]
    assert (row["message"], row["checked_at"]) == (checkup.PASSED, clock.iso(MONDAY))
    assert (job.mode, job.text, job.secrets) == ("rehearse", "Castwerk check, nothing is published", {"token": TOKEN})
    assert [job.options for job in station.jobs if job.account["id"] == second] == [
        {"tone": "loud"}, {"tone": "loud", "answers": ["Answer 1", "Answer 2"]},
    ]
    assert not station.db.all("SELECT * FROM posts") and not station.db.all("SELECT * FROM media") and not station.checkup.running


async def test_the_real_button_cannot_be_reached(station):
    account = station.account()

    async def rude(job):
        job._commit()

    station.behave = rude
    await station.all()
    assert station.check(account)["status"] == "failed" and "must not publish" in station.check(account)["message"]


async def test_a_driver_that_does_not_stop_is_red(station):
    account = station.account()

    async def careless(_job):
        return Result("https://fake.example/1")

    station.behave = careless
    await station.all()
    row = station.check(account)
    assert (row["status"], row["message"]) == ("failed", checkup.NOT_STOPPED) and "may be online" in row["hint"]


# ---------------------------------------------------------------- what goes wrong


async def test_a_run_survives_every_error(station, monkeypatch):
    accounts = [station.account() for _ in range(5)]
    left = [PageChanged("could not find “next”", hint="Look."), KeyError("oops"), asyncio.CancelledError(), RuntimeError("the site said no"), None]
    left[0].shot = "a" * 24 + ".jpg"

    async def behave(job):
        if job.post_type == "post" and (error := left.pop(0)):
            raise error
        job.commit()

    station.behave = behave
    await station.all()
    rows = [station.check(account) for account in accounts]
    assert [row["status"] for row in rows] == ["failed"] * 4 + ["passed"]
    assert (rows[0]["message"], rows[0]["hint"], rows[0]["shot"]) == ("could not find “next”", "Look.", "a" * 24 + ".jpg")
    assert [row["message"] for row in rows[1:4]] == ["KeyError: 'oops'", "the driver gave up", "the site said no"]
    assert all(station.results(account)["poll"] == "passed" for account in accounts)


async def test_a_problem_of_castwerk_itself_does_not_end_the_run(station, monkeypatch):
    first, second = station.account(), station.account("web")
    monkeypatch.setattr(station.publisher, "explain", lambda *_: 1 / 0)
    station.behave = fail(KeyError("x"))
    await station.all(account_id=first)
    assert station.check(first)["message"] == checkup.BROKE_OFF
    station.behave = station.rehearse
    await station.all(account_id=second)
    assert station.results(second) == {"post": "passed", "poll": "passed"}


async def test_a_check_that_hangs_is_ended_and_its_browser_closed(station, monkeypatch):
    first, second = station.account("web"), station.account()
    ended = []

    async def hang(job):
        if job.account["id"] == second:
            job.commit()
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(job.post_type)

    monkeypatch.setattr(checkup, "LIMIT", -60 + 0.05)  # a check without files gets 60 seconds more
    station.behave = hang
    await station.all()
    assert station.results(first) == {"post": "failed", "poll": "failed"} and station.check(first)["message"] == "this check took too long"
    assert ended == ["post", "poll"] and set(station.stopped) == {first} and station.results(second)["post"] == "passed"


def fail(error: Exception):
    async def behave(_job):
        raise error

    return behave


@pytest.mark.parametrize("error", [DriverError(f"refused {TOKEN}", hint=f"look at https://x.example/{TOKEN}"), ValueError(f"bad address {TOKEN}")])
async def test_no_credentials_in_a_result(station, error):
    account = station.account(secrets=station.vault.seal({"token": TOKEN, "server": "social.example"}))
    station.behave = fail(error)
    await station.all()
    row = station.check(account)
    assert row["status"] == "failed" and "•••" in row["message"] and TOKEN not in str(row)
    station.behave = fail(DriverError("social.example cannot be reached"))
    await station.all()
    assert station.check(account)["message"] == "social.example cannot be reached"


async def test_no_credentials_in_a_warning(station):
    account = station.account()

    async def warn(job):
        job.log("The file is on the phone", shot="b" * 24 + ".jpg")
        job.commit([f"The link {TOKEN} has no preview."])

    station.behave = warn
    await station.all()
    row = station.check(account)
    assert (row["status"], row["hint"], row["shot"]) == ("passed", "The link ••• has no preview.", "b" * 24 + ".jpg")


@pytest.mark.parametrize("error", [NeedsLogin("signed out"), NeedsHuman("a captcha", hint="Solve it.")])
async def test_an_account_that_needs_its_owner_is_marked(station, error):
    account, other = station.account("web"), station.account("web")

    async def behave(job):
        if job.account["id"] == account:
            raise error
        job.commit()

    station.behave = behave
    await station.all()
    row = station.db.one("SELECT * FROM accounts WHERE id=?", account)
    assert (row["status"], row["status_note"]) == ("needs_login", str(error))
    assert station.check(account)["hint"] == (error.hint or "Open the account, finish what the page asks for, then try again.")
    # One red mark says it. The other types would only find the same.
    assert station.results(account) == {"post": "failed", "poll": "skipped"} and station.check(account, "poll")["message"] == checkup.SIGNED_OUT
    assert station.results(other) == {"post": "passed", "poll": "passed"}


async def test_only_what_is_asked_for_runs_on_an_account_that_is_not_connected(station):
    account = station.account("web", status="new")
    await station.all()
    assert station.results(account) == {"post": "skipped", "poll": "skipped"} and not station.jobs
    station.checkup.start_one(account, "post")
    await station.finish()
    assert station.check(account)["status"] == "passed"
    assert station.db.one("SELECT status FROM accounts WHERE id=?", account)["status"] == "connected"


# ---------------------------------------------------------------- posts go first


async def test_one_after_the_other(station):
    for _ in range(3):
        station.account()
    await station.all()
    assert len(station.jobs) == 6 and station.most == 1


async def test_a_post_that_is_due_soon_goes_first(station):
    busy, other = station.account(), station.account()
    target = station.post(busy, minutes=10)
    station.checkup.start()
    work = asyncio.create_task(station.finish())
    await station.until(lambda: station.checkup._waits)
    assert station.results(busy) == {"post": "waiting", "poll": "waiting"} and station.results(other) == {"post": "passed", "poll": "passed"}
    assert station.checkup.state()["waits"] == "Waits until the planned posts are out."
    station.db.update("targets", target, due_at=clock.iso(MONDAY + timedelta(minutes=11)))
    await work
    assert station.results(busy) == {"post": "passed", "poll": "passed"} and not station.checkup._waits


async def test_a_post_that_comes_due_while_the_sample_is_made(station, monkeypatch):
    account, media, came = station.account(), station.checkup._media, []

    async def slow(kind):
        if not came:
            came.append(station.post(account))
        return await media(kind)

    monkeypatch.setattr(station.checkup, "_media", slow)
    station.checkup.start()
    work = asyncio.create_task(station.finish())
    await station.until(lambda: station.checkup._waits)
    assert not station.jobs and station.check(account)["status"] == "waiting"
    station.db.update("targets", came[0], status="done")
    await work
    assert station.check(account)["status"] == "passed"


async def test_an_account_that_is_busy_is_left_alone(station):
    account = station.account()
    station.publisher._busy_accounts.add(account)
    station.checkup.start()
    work = asyncio.create_task(station.finish())
    await station.until(lambda: station.checkup._waits)
    assert not station.jobs
    station.publisher._busy_accounts.discard(account)
    await work
    assert station.check(account)["status"] == "passed"


async def test_no_check_when_all_places_are_taken(station):
    account = station.account("web")
    limit = station.publisher._limits["browser"]
    for _ in range(station.config.max_browsers):
        await limit.acquire()
    station.checkup.start()
    work = asyncio.create_task(station.finish())
    await station.until(lambda: station.checkup._waits)
    assert not station.jobs
    limit.release()
    await work
    assert station.check(account)["status"] == "passed"


@pytest.mark.parametrize("own", [True, False])
async def test_a_check_makes_room_for_a_post(station, own):
    """Either the post is for the same account, or it waits for the only browser."""
    station.publisher._limits["browser"] = type(station.publisher._limits["browser"])(1)
    checked, order, waiting = station.account("web"), [], asyncio.Event()
    poster = checked if own else station.account("web")

    async def behave(job):
        if job.mode == "auto":
            order.append("post")
            return Result()
        order.append(f"check {job.post_type}")
        if not waiting.is_set():
            waiting.set()
            await asyncio.Event().wait()
        job.commit()

    station.behave = behave
    station.checkup.start(checked)
    work = asyncio.create_task(station.finish())
    await waiting.wait()
    assert checked in station.publisher._busy_accounts and station.publisher._limits["browser"].locked()
    with pytest.raises(RuntimeError, match="busy with another post or a check"):
        station.publisher.start_by_hand(station.post(checked, minutes=60, status="draft"), "rehearse")
    target = station.post(poster)
    station.publisher.tick()
    assert station.db.one("SELECT status FROM targets WHERE id=?", target)["status"] == "queued"
    await station.until(lambda: not station.publisher._busy_accounts or "post" in order)
    station.publisher.tick()
    await work
    assert order[:2] == ["check post", "post"] and set(order[2:]) == {"check post", "check poll"}
    assert station.results(checked) == {"post": "passed", "poll": "passed"} and not station.publisher._busy_accounts
    assert station.db.one("SELECT status FROM targets WHERE id=?", target)["status"] == "done"


async def test_while_everything_is_paused_no_post_is_in_the_way(station):
    account = station.account()
    station.post(account)
    station.db.set_setting("pause", True)
    await station.all()
    assert station.results(account) == {"post": "passed", "poll": "passed"}


async def test_a_run_does_not_wait_forever(station, monkeypatch):
    account = station.account()
    station.post(account)
    monkeypatch.setattr(checkup, "PATIENCE", 0.05)
    await station.all()
    assert station.results(account) == {"post": "skipped", "poll": "skipped"} and station.check(account)["message"] == checkup.NO_TIME


async def test_an_open_window_is_left_alone(station):
    account, filled = station.account("web"), station.account("web")
    station.used.add(account)
    station.sessions[filled] = SimpleNamespace(alive=True)
    station.post(filled, status="waiting", shot="x.jpg")
    await station.all()
    assert not station.jobs and not station.stopped
    assert station.check(account)["message"] == checkup.WINDOW and station.check(filled)["message"] == checkup.YOUR_TURN
    station.used.clear()
    station.db.run("UPDATE targets SET status='done'")
    await station.all()
    assert station.results(account) == station.results(filled) == {"post": "passed", "poll": "passed"}


async def test_a_window_that_opens_at_the_last_moment(station):
    account = station.account("web")
    station.behave = fail(BrowserBusy("the browser window of this account is open, close it first"))
    await station.all()
    assert (station.check(account)["status"], station.check(account)["message"]) == ("skipped", checkup.WINDOW)


async def test_a_post_that_waits_for_the_user_keeps_the_account(station):
    """Whoever opens the window to finish it must not find the sample there and press the real button."""
    account, other = station.account("web"), station.account("web")
    station.post(account, status="waiting")  # nothing is filled in yet
    await station.all()
    assert {job.account["id"] for job in station.jobs} == {other} and station.check(account)["message"] == checkup.YOUR_TURN


async def test_the_user_comes_before_a_check(station):
    account = station.account("web")
    target = station.post(account, status="draft")
    seen = []

    async def behave(job):
        seen.append((job.mode, job.text))
        if len(seen) == 1:
            await asyncio.Event().wait()
        job.commit()

    station.behave = behave
    station.checkup.start(account_id=account)
    run = asyncio.create_task(station.finish())
    await station.until(lambda: seen)
    assert station.checkup.uses(account) and not station.checkup.uses(account + 1)
    async with station.publisher.for_the_user(account):
        station.publisher.start_by_hand(target, "rehearse")
    await run
    assert [text for _, text in seen[:2]] == [checkup.TEXT, "Hello"] and station.results(account) == {"post": "passed", "poll": "passed"}


async def test_two_wishes_for_the_same_account(station):
    account, publisher = station.account("web"), station.publisher
    waiting, open_now = asyncio.Event(), asyncio.Event()

    async def wish(seconds):
        async with publisher.for_the_user(account, seconds):
            waiting.set()
            await open_now.wait()

    async with publisher.borrow(account, "browser"):
        second = asyncio.create_task(wish(5))
        async with publisher.for_the_user(account, 0.05):  # this one gives up
            pass
        assert publisher.needed(account, "browser")  # and the other one still wants it
    await waiting.wait()
    assert not publisher.free(account, "browser")  # nobody borrows it again while the window opens
    open_now.set()
    await second
    assert publisher.free(account, "browser") and not publisher._wanted


async def test_a_phone_that_several_accounts_share(station, monkeypatch):
    phones = {}
    monkeypatch.setattr(station.publisher, "phone", SimpleNamespace(of=lambda number: SimpleNamespace(address=phones.get(number, "shared"))))
    first, second, own = (station.account("odd") for _ in range(3))
    phones[own] = "another"
    station.post(first, status="waiting", post_type="story")
    seen = []

    async def behave(job):
        seen.append((station.checkup.uses_phone("shared"), station.checkup.uses_phone("another")))
        job.commit()

    station.behave = behave
    for account in (second, own):
        station.checkup.start_one(account, "story")
    await station.finish()
    assert station.check(second, "story")["message"] == checkup.PHONE_TAKEN and station.check(own, "story")["status"] == "passed"
    assert seen == [(False, True)] and not station.checkup.uses_phone("another")


async def test_what_changed_while_the_sample_was_made(station, monkeypatch):
    first, second = station.account("web"), station.account("web")
    real = station.checkup._job

    async def slow(account, *more):
        job = await real(account, *more)
        if account["id"] == first:
            station.post(first, status="waiting", shot="x.jpg")
        else:
            station.db.run("DELETE FROM accounts WHERE id=?", second)
        return job

    monkeypatch.setattr(station.checkup, "_job", slow)
    await station.all()
    assert not station.jobs and not station.stopped and station.check(first)["message"] == checkup.YOUR_TURN and not station.results(second)


async def test_large_files_get_more_time(station, monkeypatch):
    account = station.account()

    async def slow(job):
        await asyncio.sleep(0.2)
        job.commit()

    station.behave = slow
    monkeypatch.setattr(checkup, "LIMIT", 0.05)
    await station.all()
    assert station.check(account)["status"] == "passed"  # job.patience came on top


async def test_what_waited_goes_on_directly_after_a_check(station):
    account = station.account()
    async with station.publisher.borrow(account, "token"):
        station.publisher._loop = asyncio.get_running_loop()
        station.publisher._wake.clear()
    await asyncio.sleep(0)
    assert station.publisher._wake.is_set()


# ---------------------------------------------------------------- what is only checked when somebody asks


async def test_what_leaves_something_behind_runs_only_when_asked(station):
    account = station.account("odd")
    await station.all()
    assert station.results(account) == {"post": "passed"}
    shown = {check["post_type"]: check for check in station.checkup.state()["checks"]}
    assert "leaves a draft in the studio" in shown["clip"]["alone"] and "phone" in shown["story"]["alone"] and not shown["post"]["alone"]
    station.checkup.start_one(account, "clip")
    station.checkup.start_one(account, "story")
    await station.finish()
    assert station.results(account) == {"post": "passed", "clip": "passed", "story": "passed"}
    assert next(job for job in station.jobs if job.post_type == "clip").options == {"visibility": "private"}
    assert len(station.stopped) == 2  # the phone has nothing to do with the window of this account


def test_which_types_are_left_out():
    apart = {(driver.platform.key, kind.key) for driver in ALL.values() for kind in driver.platform.types if checkup.alone(driver.platform, kind)}
    assert apart == {("youtube", "video"), ("youtube", "short"), ("tiktok", "story"), ("twitch", "story"), ("kofi", "article"), ("pinterest", "pin")}
    types = {kind["key"]: kind for kind in ALL["youtube"].platform.public()["types"]}
    assert types["video"]["leaves"] == "a private draft in YouTube Studio" and not types["poll"]["leaves"]


async def test_the_story_of_instagram_only_proves_the_sign_in(station, monkeypatch):
    monkeypatch.setitem(DRIVERS, "instagram", Driver(instagram.PLATFORM, station.publish))
    account = station.account("instagram")
    station.checkup.start_one(account, "story")
    await station.finish()
    assert (station.check(account, "story")["status"], station.check(account, "story")["message"]) == ("passed", checkup.SIGN_IN_ONLY)


async def test_the_key_of_an_official_access_is_tried(station, monkeypatch):
    """Telegram, for example, hears nothing from its driver before the message is sent."""
    account, asked = station.account(), []

    async def verify(secrets, _options):
        asked.append(secrets)
        raise NeedsLogin("this token is not valid any more")

    monkeypatch.setitem(DRIVERS, "fake", Driver(DRIVERS["fake"].platform, station.publish, verify))
    await station.all()
    assert asked == [{"token": TOKEN}] and not station.jobs and station.check(account)["message"] == "this token is not valid any more"


# ---------------------------------------------------------------- the sample


@pytest.mark.parametrize(("platform", "post_type"), KINDS)
async def test_the_sample_suits_every_type(station, platform, post_type):
    """Not even the editor finds anything wrong with it."""
    account = station.account(platform, options={"handle": "me"} if platform == "kofi" else {})
    station.post(account, options={"subreddit": "castwerk", "board": "Clips"}, status="done")
    driver = ALL[platform]
    kind = driver.platform.type(post_type)
    options, missing = station.checkup._options(station.db.one("SELECT * FROM accounts"), driver.platform, kind)
    files = [
        station.db.insert("media", **{key: value for key, value in item.items() if key != "id"}, created_at="now")
        for item in await station.checkup._media(kind)
    ]
    text, link = checkup.TEXT if kind.max_text else "", checkup.LINK if kind.needs_link else ""
    post = {"text": text, "title": checkup.TITLE, "link": link, "media": files}
    found = check_target(station.db, post, station.db.one("SELECT * FROM accounts"), post_type, options)
    assert not missing and found["errors"] == []


async def test_files_take_the_shape_of_the_type(station, monkeypatch):
    rules = {
        "picture": MediaRule(max_count=4), "two": MediaRule(min_count=2, max_count=10, min_aspect=1, max_aspect=1, max_width=320),
        "video": MediaRule(kinds=("video",), min_count=1, min_aspect=16 / 9, max_aspect=16 / 9, max_width=320, still_seconds=7),
        "document": MediaRule(kinds=("image", "document"), min_count=1, max_count=20, bind=True, alike=True), "text": MediaRule(max_count=0),
    }
    platform = Platform(
        key="shapes", name="Shapes", color="#000000", method="token", risk="low", risk_note="",
        types=(*(PostType(name, name, rule) for name, rule in rules.items()), PostType("poll", "Poll", MediaRule(max_count=4), options=(answers_of(4, 20),))),
    )
    monkeypatch.setitem(DRIVERS, "shapes", Driver(platform, station.publish))
    station.account("shapes")
    await station.all()
    files = {job.post_type: job.files for job in station.jobs}
    assert [(name, [file.kind for file in found]) for name, found in files.items()] == [
        ("picture", ["image"]), ("two", ["image", "image"]), ("video", ["video"]), ("document", ["document"]), ("text", []), ("poll", []),
    ]
    square, clip, pages = [await probe(files[name][0].path) for name in ("two", "video", "document")]
    assert square["width"] == square["height"] and files["two"][0].path.read_bytes() != files["two"][1].path.read_bytes()
    assert clip["width"] / clip["height"] == pytest.approx(16 / 9, abs=0.02) and clip["has_audio"] and 7.5 < clip["duration"] < 8.5 and pages["pages"] == 2
    assert not station.db.all("SELECT * FROM media") and not list(station.config.media_dir.iterdir())


def needy(station, monkeypatch):
    options = (
        Option("subreddit", "Community", required=True), Option("title", "Title", required=True), Option("flair", "Flair"),
        Option("mood", "Mood", required=True, default="calm"),
    )
    kinds = tuple(PostType(name, name, MediaRule(max_count=0), needs_link=name == "link", options=options) for name in ("text", "link"))
    platform = Platform(key="needy", name="Needy", color="#000000", method="token", risk="low", risk_note="", types=kinds)
    monkeypatch.setitem(DRIVERS, "needy", Driver(platform, station.publish))
    return station.account("needy")


async def test_a_community_comes_from_the_newest_post_that_has_one(station, monkeypatch):
    account = needy(station, monkeypatch)
    station.post(account, options={"subreddit": "old", "flair": "Old"}, status="done", post_type="text")
    station.post(account, options={"subreddit": "castwerk", "flair": "News", "text": "mine"}, status="done", post_type="text")
    station.post(account, options={"subreddit": " ", "flair": "Lost"}, status="draft", post_type="text")
    station.post(station.account("needy"), options={"subreddit": "other"}, status="done", post_type="text")
    await station.all(account_id=account)
    assert [(job.post_type, job.options, job.title, job.link) for job in station.jobs] == [
        ("text", {"subreddit": "castwerk", "flair": "News"}, "Castwerk check", ""), ("link", {"subreddit": "castwerk", "flair": "News"}, "Castwerk check", "https://example.com"),
    ]


async def test_without_a_community_there_is_no_check(station, monkeypatch):
    account = needy(station, monkeypatch)
    await station.all()
    row = station.check(account, "text")
    assert not station.jobs and (row["status"], row["message"]) == ("skipped", "Choose a community once in a post, then this can be checked.")


# ---------------------------------------------------------------- restart and stop


async def test_after_a_restart_nothing_looks_as_if_it_still_ran(station):
    account, started = station.account(), asyncio.Event()

    async def hang(_job):
        started.set()
        await asyncio.Event().wait()

    station.behave = hang
    run = asyncio.create_task(station.checkup.run())
    await asyncio.sleep(0)
    station.checkup.start()
    await started.wait()
    assert station.results(account) == {"post": "running", "poll": "waiting"} and station.active == 1
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    assert not station.active and not station.publisher._busy_accounts
    station.boot()
    run = asyncio.create_task(station.checkup.run())
    await station.until(lambda: set(station.results(account).values()) == {"skipped"})
    assert "restarted" in station.check(account)["message"] and not station.checkup.running
    station.behave = station.rehearse
    station.checkup.start()
    await station.until(lambda: set(station.results(account).values()) == {"passed"})
    run.cancel()


async def test_stop_keeps_the_last_results(station):
    first, second = station.account(), station.account()
    station.behave = fail(PageChanged("could not find “next”"))
    await station.all(account_id=first)
    started, go_on = asyncio.Event(), asyncio.Event()

    async def slow(job):
        started.set()
        await go_on.wait()
        job.commit()

    station.behave = slow
    station.checkup.start()
    work = asyncio.create_task(station.finish())
    await started.wait()
    station.checkup.stop()
    assert station.results(first) == {"post": "running", "poll": "failed"} and station.results(second) == {} and station.checkup.running
    go_on.set()
    await work
    assert station.results(first) == {"post": "passed", "poll": "failed"} and station.check(first, "poll")["message"] == "could not find “next”"


async def test_stop_while_a_post_interrupts(station):
    account, started = station.account(), asyncio.Event()
    await station.all()

    async def hang(_job):
        started.set()
        await asyncio.Event().wait()

    station.behave = hang
    station.checkup.start()
    work = asyncio.create_task(station.finish())
    await started.wait()
    station.checkup.stop()
    station.post(account)
    await work
    assert station.results(account) == {"post": "passed", "poll": "passed"}


async def test_an_account_that_was_removed_meanwhile(station):
    first, second = station.account(), station.account()

    async def remove(job):
        station.db.run("DELETE FROM accounts WHERE id=?", first)
        job.commit()

    station.behave = remove
    await station.all()
    assert not station.results(first) and station.results(second) == {"post": "passed", "poll": "passed"}
    station.checkup.start()
    station.db.run("DELETE FROM accounts WHERE id=?", second)
    station.checkup.stop()
    assert not station.checkup.running


# ---------------------------------------------------------------- every week


@pytest.fixture
def weekly(station):
    station.db.set_setting("checkup", "weekly")
    station.db.set_setting("timezone", "Europe/Berlin")
    station.time = MONDAY - timedelta(days=2)
    station.checkup._start_weekly()  # the choice is a few days old
    assert not station.checkup.running
    return station


async def test_once_a_week_at_the_chosen_time(weekly):
    account = weekly.account()
    for hours, runs in ((-1, 0), (0, 1), (1, 1), (24 * 6, 1), (24 * 7 - 1, 2), (24 * 7, 2)):  # after the change to summer time it is an hour earlier
        weekly.time = MONDAY + timedelta(hours=hours)
        weekly.checkup._start_weekly()
        await weekly.finish()
        assert len(weekly.jobs) == runs * 2, hours
    assert weekly.checkup.state()["last_run"] == clock.iso(MONDAY + timedelta(days=7, hours=-1)) and weekly.check(account)["status"] == "passed"


async def test_not_twice_after_a_restart_or_another_choice(weekly):
    weekly.account()
    weekly.time = MONDAY
    weekly.checkup._start_weekly()  # and the power fails
    weekly.boot()
    weekly.checkup._start_weekly()
    assert not weekly.checkup.running
    weekly.db.set_setting("checkup_day", 3)
    weekly.checkup._start_weekly()
    weekly.time += timedelta(days=3)
    weekly.checkup._start_weekly()
    assert not weekly.checkup.running
    weekly.time += timedelta(days=7)
    weekly.checkup._start_weekly()
    assert weekly.checkup.running


@pytest.mark.parametrize(("hours", "starts"), [(23, True), (25, False)])
async def test_later_when_the_computer_was_off(weekly, hours, starts):
    weekly.account()
    weekly.time = MONDAY + timedelta(hours=hours)
    weekly.boot()
    weekly.checkup._start_weekly()
    assert weekly.checkup.running is starts


async def test_a_time_that_was_over_when_it_was_chosen_does_not_count(station):
    station.account()
    station.time = MONDAY + timedelta(hours=3)
    station.db.set_setting("checkup", "weekly")
    station.checkup._start_weekly()
    assert not station.checkup.running
    assert station.checkup.state()["next_run"] == clock.iso(MONDAY + timedelta(days=7, hours=-1))  # summer time has begun
    station.time = MONDAY + timedelta(days=7)
    station.checkup._start_weekly()
    assert station.checkup.running


async def test_a_time_only_seconds_away_counts(station):
    """The next look comes up to 20 seconds later, or after a run that takes an hour."""
    station.account()
    station.time = MONDAY - timedelta(seconds=5)
    station.db.set_setting("checkup", "weekly")
    station.checkup.plan()  # this happens when the settings are saved
    station.time = MONDAY + timedelta(seconds=15)
    station.checkup._start_weekly()
    assert station.checkup.running and station.checkup.state()["next_run"] == clock.iso(MONDAY + timedelta(days=7, hours=-1))  # summer time has begun


async def test_the_day_is_changed_after_this_week_had_its_run(weekly):
    weekly.account()
    weekly.time = MONDAY
    weekly.checkup._start_weekly()
    await weekly.finish()
    weekly.db.set_setting("checkup_day", 2)
    weekly.checkup.plan()
    promised = clock.parse(weekly.checkup.state()["next_run"])
    weekly.time = MONDAY + timedelta(days=2, minutes=1)
    weekly.checkup._start_weekly()
    assert not weekly.checkup.running and promised > weekly.time
    weekly.time = promised
    weekly.checkup._start_weekly()
    assert weekly.checkup.running


async def test_never_and_paused(weekly):
    account = weekly.account()
    weekly.time = MONDAY
    weekly.db.set_setting("pause", True)
    weekly.checkup._start_weekly()
    assert not weekly.checkup.running
    weekly.db.set_setting("pause", False)
    weekly.checkup._start_weekly()
    weekly.db.set_setting("pause", True)  # also in the middle
    work = asyncio.create_task(weekly.finish())
    await weekly.until(lambda: weekly.checkup._waits)
    assert "paused" in weekly.checkup._waits and not weekly.jobs
    weekly.db.set_setting("pause", False)
    await work
    assert weekly.check(account)["status"] == "passed"
    weekly.time += timedelta(days=7)
    weekly.db.set_setting("checkup", "never")
    weekly.checkup._start_weekly()
    assert not weekly.checkup.running


@pytest.mark.parametrize(("wanted", "red", "sent"), [
    ("problems", False, 0), ("problems", True, 1), ("all", False, 1), ("all", True, 1), ("never", True, 0), ("never", False, 0),
])
async def test_one_message_about_a_weekly_run(weekly, monkeypatch, wanted, red, sent):
    texts = []

    async def send(address, text):
        texts.append((address, text))

    monkeypatch.setattr(checkup, "send_notification", send)
    weekly.db.set_setting("notify_url", "https://ntfy.example/x")
    weekly.db.set_setting("notify_on", wanted)
    weekly.account()
    weekly.used.add(weekly.account("web"))  # its window is open
    if red:
        weekly.behave = fail(PageChanged(f"could not find “{TOKEN}”"))
    await weekly.all()
    assert not texts  # somebody sat in front of this one
    weekly.time = MONDAY
    weekly.checkup._start_weekly()
    await weekly.finish()
    assert len(texts) == sent
    if sent:
        lines = texts[0][1].splitlines()
        assert lines[0] == ("The weekly check found 2 problems." if red else "The weekly check found no problems.")
        assert lines[1] == "Post types that could not be checked: 2."
        assert lines[2:] == ["My fake (Fake), Post: could not find “•••”", "My fake (Fake), Poll: could not find “•••”"][: 2 * red]


async def test_an_account_that_is_signed_out_is_a_problem(weekly, monkeypatch):
    texts = []

    async def send(_address, text):
        texts.append(text)

    monkeypatch.setattr(checkup, "send_notification", send)
    weekly.db.set_setting("notify_url", "https://ntfy.example/x")
    weekly.account(), weekly.account("web", status="needs_login")
    weekly.time = MONDAY
    weekly.checkup._start_weekly()
    await weekly.finish()
    assert texts == [f"The weekly check found one problem.\nMy web (Web): {checkup.SIGNED_OUT}"]


async def test_no_message_after_stop(weekly, monkeypatch):
    texts = []
    monkeypatch.setattr(checkup, "send_notification", lambda *text: texts.append(text))
    weekly.db.set_setting("notify_url", "https://ntfy.example/x")
    weekly.db.set_setting("notify_on", "all")
    weekly.account()
    weekly.time = MONDAY

    async def stop(job):
        weekly.checkup.stop()
        job.commit()

    weekly.behave = stop
    weekly.checkup._start_weekly()
    await weekly.finish()
    assert len(weekly.jobs) == 1 and not texts


# ---------------------------------------------------------------- the web interface


@asynccontextmanager
async def web(station):
    app = FastAPI()
    app.include_router(checkup.routes(station.checkup))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://castwerk.local") as client:
        yield client


async def test_the_endpoints(station):
    account, odd = station.account(), station.account("odd")
    phone = station.account("twitch")
    async with web(station) as client:
        events = station.bus.subscribe()
        assert (await client.get("/api/checkup")).json() | {"checks": 0} == {
            "running": False, "current": None, "left": 0, "waits": "", "last_run": None, "next_run": None, "checks": 0,
        }
        for body, code in (
            ({"account_id": 99}, 404), ({"account_id": 99, "post_type": "post"}, 404), ({"account_id": account, "post_type": "nothing"}, 422),
            ({"post_type": "post"}, 422), ({"account_id": phone}, 409),
        ):
            assert (await client.post("/api/checkup", json=body)).status_code == code, body
        assert not station.checkup.running and not station.checkup.state()["last_run"]
        state = (await client.post("/api/checkup", json={})).json()
        assert state["running"] and state["left"] == 3 and state["last_run"] == clock.iso(MONDAY)
        for body in ({}, {"account_id": account}):
            assert (await client.post("/api/checkup", json=body)).status_code == 409
        # A single one can be queued, and it comes first. Asking twice changes nothing.
        for post_type, left in (("clip", 4), ("post", 4), ("post", 4)):
            assert (await client.post("/api/checkup", json={"account_id": odd, "post_type": post_type})).json()["left"] == left
        await station.finish()
        assert [(job.account["id"], job.post_type) for job in station.jobs] == [(odd, "post"), (odd, "clip"), (account, "post"), (account, "poll")]
        shown = [(check["account_id"], check["post_type"], check["status"]) for check in (await client.get("/api/checkup")).json()["checks"]]
        assert shown == [
            (account, "post", "passed"), (account, "poll", "passed"), (odd, "post", "passed"), (odd, "clip", "passed"), (odd, "story", ""), (phone, "story", ""),
        ]
        kinds = [events.get_nowait()["kind"] for _ in range(events.qsize())]
        assert {"checkup", "accounts"} == set(kinds)
        await client.post("/api/checkup", json={"account_id": account})
        assert (await client.delete("/api/checkup")).json()["running"] is False and station.check(account)["status"] == "passed"


async def test_the_current_one_is_shown_and_not_started_twice(station):
    account, started, go_on = station.account(), asyncio.Event(), asyncio.Event()

    async def slow(job):
        started.set()
        await go_on.wait()
        job.commit()

    station.behave = slow
    async with web(station) as client:
        await client.post("/api/checkup", json={"account_id": account, "post_type": "post"})
        work = asyncio.create_task(station.finish())
        await started.wait()
        state = (await client.post("/api/checkup", json={"account_id": account, "post_type": "post"})).json()
        assert (state["current"], state["left"], state["checks"][0]["status"]) == ({"account_id": account, "post_type": "post"}, 0, "running")
        go_on.set()
        await work
    assert len(station.jobs) == 1


async def test_not_for_scripts_and_not_for_strangers(config):
    app = create_app(config)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost", headers={"X-Castwerk": "1"}) as client:
            assert [(await client.request(method, "/api/checkup", json={})).status_code for method in ("GET", "POST", "DELETE")] == [401] * 3
            assert (await client.post("/api/setup", json={"password": "correct horse battery"})).status_code == 200
            assert (await client.get("/api/checkup")).status_code == 200
            key = (await client.post("/api/keys", json={"name": "script"})).json()["key"]
            script = {"Authorization": f"Bearer {key}"}
            assert [(await client.request(method, "/api/checkup", json={}, headers=script)).status_code for method in ("GET", "POST", "DELETE")] == [403] * 3
    finally:
        app.state.db.close()


# ---------------------------------------------------------------- a real driver on a copy of the website


class Replica(FakeBrowsers):
    sessions: dict = {}

    @staticmethod
    def in_use(_account_id):
        return False

    async def stop(self, _account_id):
        pass


async def test_a_real_driver_on_a_copy_of_the_website(station):
    """Reddit: the picture shows the form that is filled in, and the copy never gets a post."""
    browsers = Replica({"https://www.reddit.com/": "reddit.html"})
    station.checkup.browsers = browsers
    account = station.account("reddit")
    station.post(account, options={"subreddit": "castwerk"}, status="done", post_type="text")
    station.checkup.start_one(account, "text")
    await station.finish()
    row = station.check(account, "text")
    assert row["status"] == "passed" and re.fullmatch(r"[0-9a-f]{24}\.jpg", row["shot"]) and Path(station.config.shots_dir / row["shot"]).stat().st_size > 5000
    assert not [request for request in browsers.requests if request.startswith("POST")]
    browsers.pages["https://www.reddit.com/r/"] = "302:https://www.reddit.com/login"  # the site has forgotten the sign-in
    station.checkup.start_one(account, "text")
    await station.finish()
    row = station.check(account, "text")
    assert (row["status"], row["message"]) == ("failed", "this account is signed out") and (station.config.shots_dir / row["shot"]).is_file()
    assert station.db.one("SELECT status FROM accounts WHERE id=?", account)["status"] == "needs_login"
