"""Posts that go out when the stream starts: never twice for one evening, and never for a stream that is long running."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

import httpx
import pytest

from castwerk import clock, live
from castwerk.compose import check_target
from castwerk.db import Database
from castwerk.events import Bus
from castwerk.keys import allowed
from castwerk.language import current
from castwerk.live import Watcher, fill, script
from castwerk.vault import Vault

START = datetime(2027, 1, 8, 18, 0, tzinfo=timezone.utc)
APP = "abcdefghijklmnopqrst123456789"


class Twitch:
    """Answers like the documentation of Twitch from October 2026."""

    def __init__(self) -> None:
        self.live: dict | None = None
        self.access, self.refresh, self.number = "a0", "r0", 0
        self.pending, self.secret, self.broken, self.dead = 1, "", 0, False
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host in ("id.twitch.tv", "api.twitch.tv")
        self.calls.append(request.url.path.rsplit("/", 1)[1])
        if self.broken:
            return httpx.Response(self.broken, json={"message": "later"})
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        path = request.url.path
        if path == "/oauth2/device":
            if form["client_id"] != APP:
                return self.no(400, "invalid client")
            return httpx.Response(200, json={
                "device_code": "dev", "expires_in": 1800, "interval": 0, "user_code": "ABCDEFGH",
                "verification_uri": "https://www.twitch.tv/activate?public=true&device-code=ABCDEFGH",
            })
        if path == "/oauth2/token" and form["grant_type"].endswith("device_code"):
            self.pending -= 1
            return self.no(400, "authorization_pending") if self.pending >= 0 else self.tokens()
        if path == "/oauth2/token":
            if self.secret and form.get("client_secret") != self.secret:
                return self.no(400, "missing client secret")
            if self.dead or form["refresh_token"] != self.refresh:
                return self.no(400, "Invalid refresh token")
            return self.tokens()
        if request.headers["authorization"].split()[1] != self.access:
            return self.no(401, "Invalid OAuth token")
        if path == "/oauth2/validate":
            return httpx.Response(200, json={"client_id": APP, "login": "mia", "user_id": "77", "scopes": [], "expires_in": 14000})
        assert path == "/helix/streams" and request.headers["client-id"] == APP and request.url.params["user_id"] == "77"
        return httpx.Response(200, json={"data": [self.live] if self.live else [], "pagination": {}})

    def tokens(self) -> httpx.Response:
        self.number += 1
        self.access, self.refresh = f"a{self.number}", f"r{self.number}"
        return httpx.Response(200, json={"access_token": self.access, "refresh_token": self.refresh, "expires_in": 14400, "scope": [], "token_type": "bearer"})

    @staticmethod
    def no(code: int, why: str) -> httpx.Response:
        return httpx.Response(code, json={"status": code, "message": why})

    def go(self, number: str, started: datetime, title: str = "Winter special", kind: str = "live") -> None:
        self.live = {
            "id": number, "user_id": "77", "user_login": "mia", "user_name": "Mia", "game_name": "Celeste", "type": kind, "title": title,
            "started_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }


class Desk:
    """A watcher with a database, a clock that the test moves, and one account."""

    def __init__(self, config) -> None:
        self.time = START
        self.db, self.vault, self.woken, self.told = Database(config.db_path), Vault(config.data_dir), 0, []
        self.db.insert("brands", name="Brand", created_at="now")
        self.account = self.db.insert("accounts", brand_id=1, platform="discord", label="D", status="connected", created_at="now")
        self.boot()

    def boot(self) -> None:
        self.watcher = Watcher(self.db, Bus(), self.vault, self)

    def wake(self) -> None:
        self.woken += 1

    def tell(self, text: str) -> None:
        self.told.append(text)

    def arm(self, text: str = "Live: {title} ({game}) {link}", on_live: str = "always", **options) -> int:
        post = self.db.insert("posts", brand_id=1, text=text, status="live", on_live=on_live, timezone="Europe/Berlin", created_at="now", updated_at="now")
        self.db.insert("targets", post_id=post, account_id=self.account, post_type="message", options=options)
        return post

    async def pass_time(self, minutes: float, every: float = 60) -> None:
        end = self.time + timedelta(minutes=minutes)
        while self.time < end:
            self.time = min(end, self.time + timedelta(seconds=every))
            await self.watcher.look()

    @property
    def out(self) -> list[dict]:
        return self.db.all("SELECT p.text, t.* FROM targets t JOIN posts p ON p.id=t.post_id WHERE t.status='queued' ORDER BY t.id")


@pytest.fixture
def desk(config, monkeypatch):
    desk = Desk(config)
    monkeypatch.setattr(clock, "now", lambda: desk.time)
    yield desk
    desk.db.close()


@pytest.fixture
def twitch(monkeypatch):
    server, real = Twitch(), httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **more: real(**more, transport=httpx.MockTransport(server)))
    monkeypatch.setattr(live.asyncio, "sleep", lambda _seconds, real=asyncio.sleep: real(0))
    return server


@pytest.fixture
async def connected(desk, twitch):
    await desk.watcher.connect(APP, "")
    await desk.watcher._connecting
    assert desk.watcher.public()["twitch"]["connected"]
    return desk


def test_what_is_not_known_leaves_no_gap():
    info = {"title": "Winter special", "game": "", "link": "https://www.twitch.tv/mia"}
    assert fill("Live: {title}\nGame: {game}\n{link}", info) == "Live: Winter special\nGame:\nhttps://www.twitch.tv/mia"
    assert fill("Now {game} live!  {title}", {}) == "Now live!" and fill("{other} {title}", info) == "{other} Winter special"
    assert fill("Live: {title} ({game}) {link}", {}) == "Live:" and fill("Playing {game}, {title}!", {"title": "Hi"}) == "Playing, Hi!"
    assert fill("a  b   {title}\n   c", {"title": "x"}) == "a  b   x\n   c" and fill("  as it is  ", {}) == "  as it is  "
    assert fill("{title}", {"title": "{link}{game}", "game": "G"}) == "{link}{game}"
    for text, rest in {
        "Live: „{title}“": "Live:", '"{title}" live now': "live now", "**{title}** live": "live", "({title}, {game})": "", "(playing {game}) x": "(playing) x",
        "#{game} #live": "#live", "{title} – {game} – live": "live", "live – {game} – {title}": "live", "A | {game} | B": "A | B", "A {title} {game} B": "A B",
        "It's {game}, isn't it?": "It's, isn't it?", "one\n{title}\ntwo": "one\n\ntwo", "🎮 {game} 🎉": "🎮 🎉",
    }.items():
        assert fill(text, {}) == rest, text


# ---------------------------------------------------------------- Twitch


async def test_a_stream_sends_the_posts_once(connected, twitch):
    desk = connected
    desk.arm()
    await desk.pass_time(5)
    assert not desk.out
    twitch.go("s1", desk.time)
    await desk.pass_time(1)
    assert not desk.out and desk.watcher.public()["waiting"]  # a moment to change one's mind
    await desk.pass_time(3)
    [sent] = desk.out
    assert sent["text"] == "Live: Winter special (Celeste) https://www.twitch.tv/mia" and sent["due_at"] and desk.woken
    await desk.pass_time(300)
    assert len(desk.out) == 1 and desk.watcher.public()["live"]
    assert desk.db.one("SELECT COUNT(*) AS n FROM posts WHERE status='live'")["n"] == 1  # it waits for the next stream


async def test_a_break_is_the_same_stream(connected, twitch):
    desk = connected
    desk.arm()
    twitch.go("s1", desk.time)
    await desk.pass_time(120)
    twitch.live = None
    await desk.pass_time(10)
    twitch.go("s2", desk.time)
    await desk.pass_time(30)
    assert len(desk.out) == 1 and "same stream" in desk.watcher.public()["note"]
    twitch.live = None
    await desk.pass_time(22 * 60)
    twitch.go("s3", desk.time)
    await desk.pass_time(5)
    assert len(desk.out) == 2


async def test_again_within_a_few_hours_is_no_news(connected, twitch):
    desk = connected
    desk.arm()
    twitch.go("s1", desk.time)
    await desk.pass_time(30)
    twitch.live = None
    await desk.pass_time(120)
    twitch.go("s2", desk.time)
    await desk.pass_time(10)
    assert len(desk.out) == 1
    desk.watcher.db.set_setting("live_again", 1)
    twitch.live = None
    await desk.pass_time(70)
    twitch.go("s3", desk.time)
    await desk.pass_time(10)
    assert len(desk.out) == 2


async def test_a_restart_changes_nothing(connected, twitch):
    desk = connected
    desk.arm()
    twitch.go("s1", desk.time)
    await desk.pass_time(1)
    desk.boot()  # while the start was still waiting
    await desk.pass_time(3)
    desk.boot()
    await desk.pass_time(10)
    assert len(desk.out) == 1


async def test_a_stream_that_runs_for_hours_is_no_news(connected, twitch):
    connected.arm()
    twitch.go("s1", connected.time - timedelta(hours=2))
    await connected.pass_time(10)
    assert not connected.out


async def test_over_before_anything_went_out(connected, twitch):
    desk = connected
    desk.watcher.db.set_setting("live_delay", 5)
    desk.arm()
    twitch.go("s1", desk.time)
    await desk.pass_time(2)
    twitch.live = None
    await desk.pass_time(20)
    assert not desk.out and "over again" in desk.watcher.public()["note"]
    twitch.go("s2", desk.time)  # the test before the real one
    await desk.pass_time(2)
    twitch.live, kept = None, twitch.live
    await desk.pass_time(1)  # Twitch loses it for a moment
    twitch.live = kept
    await desk.pass_time(6)
    assert len(desk.out) == 1


@pytest.mark.parametrize("broken", [500, 429])
async def test_no_answer_is_no_statement(connected, twitch, broken):
    connected.arm()
    twitch.broken = broken
    await connected.pass_time(30)
    assert not connected.out and connected.watcher.public()["twitch"]["error"] and connected.watcher.public()["twitch"]["connected"]
    twitch.broken = 0
    twitch.go("s1", connected.time, kind="")  # Twitch leaves the type empty when something is wrong
    await connected.pass_time(5)
    assert not connected.out and not connected.watcher.public()["twitch"]["error"]


async def test_the_connection_is_renewed(connected, twitch):
    connected.arm()
    twitch.access = "expired meanwhile"
    twitch.go("s1", connected.time)
    await connected.pass_time(5)
    assert len(connected.out) == 1 and connected.watcher.twitch.account["refresh"] == twitch.refresh
    twitch.access, twitch.dead = "gone", True
    await connected.pass_time(10)
    assert "connect it again" in connected.told[0] and len(connected.told) == 1
    assert connected.watcher.twitch.account["refresh"] == twitch.refresh  # Twitch may have been wrong, so it is kept
    twitch.dead = False
    await connected.pass_time(2)
    assert not connected.watcher.public()["twitch"]["error"]


async def test_connecting(desk, twitch):
    for wrong in ("", "no id"):
        with pytest.raises(live.TwitchError, match="not a client ID"):
            await desk.watcher.connect(wrong, "")
    with pytest.raises(live.TwitchError, match="invalid client"):
        await desk.watcher.connect("x" * 30, "")
    twitch.secret = "s3cret"
    await desk.watcher.connect(APP, "")
    assert desk.watcher.public()["twitch"]["url"].endswith("public=true&device-code=ABCDEFGH") and desk.watcher.public()["twitch"]["code"] == "ABCDEFGH"
    await desk.watcher._connecting
    assert "Confidential" in desk.watcher.public()["twitch"]["code_error"] and not desk.watcher.public()["twitch"]["connected"]
    twitch.pending = 3
    await desk.watcher.connect(APP, " s3cret ")
    await desk.watcher._connecting
    assert desk.watcher.public()["twitch"] | {"code": ""} == {
        "connected": True, "login": "mia", "error": "", "ready": bool(live.CLIENT_ID), "code": "", "url": "", "code_error": "",
    }
    assert "s3cret" not in json.dumps(desk.db.all("SELECT * FROM settings"))


async def test_twitch_facts_are_forgotten_after_a_day(connected, twitch):
    connected.arm()
    twitch.go("s1", connected.time)
    await connected.pass_time(10)
    twitch.live = None
    await connected.pass_time(24 * 60, every=600)
    assert connected.watcher.memory["info"] == {} and connected.watcher.memory["ids"] == [] and connected.watcher.memory["fired"]


# ---------------------------------------------------------------- OBS


async def test_obs_alone(desk):
    desk.arm("Live now! {title}")
    assert desk.watcher.announced({}) and not desk.watcher.announced({})
    await desk.pass_time(1, every=20)
    assert not desk.out
    await desk.pass_time(2, every=20)
    assert [sent["text"] for sent in desk.out] == ["Live now!"]
    desk.time += timedelta(hours=1)
    desk.watcher.stopped()
    desk.time += timedelta(minutes=2)
    assert not desk.watcher.announced({})  # only the program was restarted
    await desk.pass_time(10)
    assert len(desk.out) == 1


async def test_a_short_test_in_obs(desk):
    desk.arm()
    desk.watcher.announced({})
    desk.watcher.stopped()
    await desk.pass_time(10)
    assert not desk.out
    assert desk.watcher.announced({})  # and now for real
    await desk.pass_time(5)
    assert len(desk.out) == 1


async def test_a_message_that_comes_late(desk):
    desk.arm()
    assert desk.watcher.announced({}, (desk.time - timedelta(minutes=4)).timestamp())
    await desk.pass_time(1)
    assert len(desk.out) == 1  # the time it took counts


async def test_a_computer_with_a_wrong_clock(desk):
    desk.arm()
    assert desk.watcher.announced({}, (desk.time - timedelta(hours=2)).timestamp())
    await desk.pass_time(1)
    assert not desk.out
    await desk.pass_time(2)
    assert len(desk.out) == 1


async def test_twitch_confirms_what_obs_says(connected, twitch):
    desk = connected
    desk.arm()
    desk.watcher.announced({})
    await desk.pass_time(10)
    assert not desk.out and "Twitch does not show" in desk.watcher.public()["note"]  # OBS sent it somewhere else
    desk.watcher.announced({})
    await desk.pass_time(1)
    twitch.go("s1", desk.time)
    await desk.pass_time(4)
    assert [sent["text"] for sent in desk.out] == ["Live: Winter special (Celeste) https://www.twitch.tv/mia"]
    await desk.pass_time(60)
    assert len(desk.out) == 1


async def test_obs_is_enough_when_twitch_is_silent(connected, twitch):
    connected.arm("Live now!")
    twitch.broken = 503
    connected.watcher.announced({})
    await connected.pass_time(4, every=20)
    assert not connected.out
    await connected.pass_time(4, every=20)
    assert len(connected.out) == 1
    twitch.broken = 0
    twitch.go("s1", connected.time - timedelta(minutes=8))
    await connected.pass_time(10)
    assert len(connected.out) == 1


async def test_a_short_test_on_the_second_evening(desk):
    """Once it was the stop of the test that made the real start look like the same stream."""
    desk.arm()
    for evening in range(1, 4):
        desk.watcher.announced({})
        desk.time += timedelta(seconds=40)
        desk.watcher.stopped()
        await desk.pass_time(5)
        assert desk.watcher.announced({})
        await desk.pass_time(180)
        desk.watcher.stopped()
        assert len(desk.out) == evening
        await desk.pass_time(20 * 60, every=300)


async def test_a_short_test_that_twitch_shows_for_longer(connected, twitch):
    desk = connected
    desk.arm()
    for evening in range(1, 4):
        desk.watcher.announced({})
        twitch.go(f"test{evening}", desk.time)
        await desk.pass_time(1.5, every=30)
        desk.watcher.stopped()
        await desk.pass_time(3)  # it is still in the cache of Twitch
        twitch.live = None
        await desk.pass_time(2)
        assert len(desk.out) == evening - 1 and "over again" in desk.watcher.public()["note"]
        desk.watcher.announced({})
        twitch.go(f"real{evening}", desk.time)
        await desk.pass_time(180)
        assert len(desk.out) == evening
        desk.watcher.stopped()
        twitch.live = None
        await desk.pass_time(20 * 60, every=300)


@pytest.mark.parametrize("twitch_knows", [False, True])
@pytest.mark.parametrize("away", [timedelta(hours=14), timedelta(days=3)])
async def test_castwerk_was_off_when_the_stream_started(connected, twitch, twitch_knows, away):
    desk = connected
    desk.arm()
    if twitch_knows:
        twitch.go("s1", desk.time)
    else:
        desk.watcher.announced({})
    await desk.pass_time(1)
    desk.time += away
    desk.boot()
    twitch.live, twitch.broken = None, 503  # the network is not there yet
    await desk.pass_time(30)
    assert not desk.out and not desk.watcher.public()["waiting"] and "Castwerk was off" in desk.told[0]
    twitch.broken = 0
    twitch.go("s2", desk.time)
    await desk.pass_time(5)
    assert len(desk.out) == 1


async def test_a_short_test_that_only_twitch_shows(connected, twitch):
    desk = connected
    desk.arm()
    begin = desk.time
    await desk.pass_time(1.7, every=20)
    twitch.go("test", begin)  # Twitch is late, and the test is over already
    await desk.pass_time(1.6, every=60)
    twitch.live = None
    await desk.pass_time(4)
    assert not desk.out and "over again" in desk.watcher.public()["note"]
    twitch.go("real", desk.time)
    await desk.pass_time(5)
    assert [sent["text"] for sent in desk.out] == ["Live: Winter special (Celeste) https://www.twitch.tv/mia"]


async def test_twitch_falls_silent_after_the_start(connected, twitch):
    desk = connected
    desk.arm()
    twitch.go("s1", desk.time)
    await desk.pass_time(1)
    twitch.broken = 503
    await desk.pass_time(6)
    assert not desk.out and desk.watcher.public()["waiting"]  # it may have been a test
    twitch.broken = 0
    await desk.pass_time(1)
    assert len(desk.out) == 1


async def test_obs_crashes_in_a_test(connected, twitch):
    desk = connected
    desk.watcher.db.set_setting("live_delay", 10)
    desk.arm()
    desk.watcher.announced({})
    twitch.go("test", desk.time)
    await desk.pass_time(2)
    twitch.live = None
    await desk.pass_time(20)
    assert not desk.out
    twitch.go("real", desk.time)
    desk.watcher.announced({})
    await desk.pass_time(12)
    assert len(desk.out) == 1


async def test_a_power_cut_at_noon(connected, twitch):
    """OBS could not say that the stream is over. Twitch could."""
    desk = connected
    desk.arm()
    desk.watcher.announced({})
    twitch.go("noon", desk.time)
    await desk.pass_time(90)
    twitch.live = None
    await desk.pass_time(6 * 60)
    assert desk.watcher.announced({})
    twitch.go("evening", desk.time)
    await desk.pass_time(5)
    assert len(desk.out) == 2


async def test_a_break_that_twitch_notices_late(connected, twitch):
    desk = connected
    desk.watcher.db.set_setting("live_again", 1)
    desk.arm()
    twitch.go("s1", desk.time)
    await desk.pass_time(120)
    twitch.live = None
    await desk.pass_time(13)
    begin = desk.time
    await desk.pass_time(3)
    twitch.go("s2", begin)  # 13 minutes of break, 16 until Castwerk knows
    await desk.pass_time(10)
    assert len(desk.out) == 1


async def test_back_in_time(connected, twitch):
    connected.arm()
    twitch.go("s1", connected.time)
    await connected.pass_time(1)
    connected.time += timedelta(minutes=40)
    connected.boot()
    twitch.broken = 503
    await connected.watcher.look()
    assert connected.watcher.public()["waiting"]  # the network needs a moment
    twitch.broken = 0
    await connected.watcher.look()
    assert len(connected.out) == 1  # late, but Twitch says that the stream is running


async def test_no_start_waits_for_ever(connected, twitch):
    desk = connected
    desk.arm()
    twitch.go("s1", desk.time)
    await desk.pass_time(1)
    twitch.live = None
    await desk.pass_time(1)  # lost once, and then the connection is gone for good
    twitch.dead, twitch.access = True, "gone"
    await desk.pass_time(30)
    assert not desk.out and not desk.watcher.public()["waiting"]
    desk.time += timedelta(days=1)
    assert desk.watcher.announced({})
    await desk.pass_time(8)
    assert len(desk.out) == 1
    desk.watcher.stopped()
    desk.time += timedelta(days=1)
    assert desk.watcher.announced({})
    await desk.pass_time(0.5)
    desk.watcher.twitch.forget()  # while Twitch still had to confirm it
    await desk.pass_time(3)
    assert len(desk.out) == 2


async def test_messages_that_overtake_each_other(desk):
    desk.arm()
    first = desk.time.timestamp()
    desk.time += timedelta(seconds=20)
    desk.watcher.stopped(first + 5)
    assert not desk.watcher.announced({}, first)  # the test is over already
    await desk.pass_time(10)
    assert not desk.out
    first = desk.time.timestamp()
    desk.time += timedelta(seconds=20)
    assert desk.watcher.announced({}, first + 8)
    assert not desk.watcher.announced({}, first + 8)  # it came twice
    desk.watcher.stopped(first + 5)  # that of the test before
    await desk.pass_time(10)
    assert len(desk.out) == 1 and not desk.watcher.public()["note"]


async def test_obs_crashes_late_in_the_evening(desk):
    desk.arm()
    desk.watcher.announced({})
    await desk.pass_time(270, every=300)
    assert not desk.watcher.announced({})
    await desk.pass_time(10)
    assert len(desk.out) == 1
    desk.time += timedelta(hours=20)
    assert desk.watcher.announced({})


async def test_what_the_page_shows(connected, twitch):
    desk = connected
    desk.arm()
    said = []
    desk.watcher.bus.send = said.append
    twitch.go("s1", desk.time)
    await desk.pass_time(10)
    assert desk.watcher.public()["live"] and desk.watcher.public()["title"] == "Winter special"
    said.clear()
    twitch.live = None
    await desk.pass_time(10)
    assert not desk.watcher.public()["live"] and "live" in said  # an open page hears of the end
    twitch.broken = 500
    await desk.pass_time(1)
    twitch.broken = 0
    said.clear()
    await desk.pass_time(1)
    assert "live" in said and not desk.watcher.public()["twitch"]["error"]


async def test_what_the_page_shows_with_obs_alone(desk):
    desk.arm()
    desk.watcher.announced({})
    await desk.pass_time(30)
    assert desk.watcher.public()["live"] and desk.watcher.public()["heard"]
    desk.watcher.stopped()
    assert not desk.watcher.public()["live"]


async def test_streams_to_other_places(connected, twitch):
    desk = connected
    desk.arm("Live: {title}")
    desk.watcher.db.set_setting("live_confirm", False)
    desk.watcher.announced({})
    await desk.pass_time(3)
    assert [sent["text"] for sent in desk.out] == ["Live:"] and desk.watcher.public()["live"]


async def test_disconnected_while_a_new_token_is_on_its_way(connected, twitch, monkeypatch):
    watcher, real = connected.watcher, connected.watcher.twitch._renewed
    twitch.access = "expired"

    async def slow(account):
        watcher.twitch.forget()
        return await real(account)

    monkeypatch.setattr(watcher.twitch, "_renewed", slow)
    await watcher.look()
    assert not watcher.twitch.account and not watcher.public()["twitch"]["error"]


# ---------------------------------------------------------------- the posts


def restore(desk) -> None:
    """A backup is put in place, see backup.py. The memory in it is the one from now."""
    live.restored(desk.db, clock.iso(desk.time))
    desk.boot()


async def test_a_stream_from_before_the_restore(connected, twitch):
    """The old installation may have announced it already."""
    desk = connected
    desk.arm()
    twitch.go("s1", desk.time - timedelta(minutes=10))  # nothing in the backup knows of it
    restore(desk)
    await desk.pass_time(60)
    assert not desk.out and "before Castwerk was restored" in desk.watcher.public()["note"]
    twitch.live = None
    await desk.pass_time(10)
    twitch.go("s2", desk.time)  # it only broke off
    await desk.pass_time(60)
    assert not desk.out
    twitch.live = None
    await desk.pass_time(20)
    twitch.go("s3", desk.time)
    await desk.pass_time(5)
    assert len(desk.out) == 1


async def test_a_message_from_before_the_restore(desk):
    desk.arm()
    restore(desk)
    desk.time += timedelta(minutes=1)
    assert not desk.watcher.announced({}, (desk.time - timedelta(minutes=3)).timestamp())
    desk.watcher.stopped()
    await desk.pass_time(10)
    assert not desk.watcher.announced({})  # it only broke off
    await desk.pass_time(10)
    assert not desk.out


@pytest.mark.parametrize("with_twitch", [False, True])
async def test_a_stream_right_after_the_restore(desk, twitch, with_twitch):
    """Somebody moves to a new computer shortly before the stream. The backup is from the last one, in the middle of it."""
    if with_twitch:
        await desk.watcher.connect(APP, "")
        await desk.watcher._connecting
    desk.arm()
    desk.watcher.announced({})
    if with_twitch:
        twitch.go("s1", desk.time)
    await desk.pass_time(30)
    assert len(desk.out) == 1
    twitch.live = None
    desk.time += timedelta(hours=6)
    restore(desk)
    await desk.pass_time(1)
    assert not desk.watcher.public()["live"]
    if with_twitch:
        twitch.go("s2", desk.time)
    assert desk.watcher.announced({})
    await desk.pass_time(5)
    assert len(desk.out) == 2


async def test_a_restore_while_a_start_waits(desk):
    desk.arm()
    desk.watcher.announced({})
    restore(desk)
    await desk.pass_time(10)
    assert not desk.out


async def test_only_the_next_stream(desk):
    post = desk.arm("Once: {title}", on_live="once")
    desk.watcher.fire({"title": "Hi"})
    [row] = desk.db.all("SELECT * FROM posts")
    assert (row["id"], row["status"], row["on_live"], row["text"]) == (post, "scheduled", "", "Once: Hi") and len(desk.out) == 1
    desk.watcher.fire({"title": "Hi"})
    assert len(desk.out) == 1


async def test_sent_by_hand(connected, twitch):
    desk = connected
    mine, other = desk.arm("Mine: {title} {link}"), desk.arm("Other: {title}")
    twitch.go("s1", desk.time, title="Tuesday")
    await desk.pass_time(60)
    twitch.live = None
    await desk.pass_time(20 * 60, every=300)
    assert len(desk.out) == 2
    assert await desk.watcher.now([mine]) == 1
    assert desk.out[-1]["text"] == "Mine: https://www.twitch.tv/mia"  # not the title of yesterday, and nothing of others
    await desk.pass_time(10)
    twitch.go("s2", desk.time, title="Wednesday")
    await desk.pass_time(10)
    assert [sent["text"] for sent in desk.out[3:]] == ["Other: Wednesday"] and "by hand" in desk.watcher.public()["note"]
    assert await desk.watcher.now([mine, other, 999]) == 2 and desk.out[-1]["text"] == "Other: Wednesday"
    assert await desk.watcher.now([mine, other]) == 0  # pressed twice, or while it went out by itself


async def test_long_names_are_cut_where_they_do_not_fit(desk):
    other = desk.db.insert("accounts", brand_id=1, platform="x", label="X", status="connected", created_at="now")
    post = desk.arm("x" * 200 + " {title}")
    desk.db.insert("targets", post_id=post, account_id=other, post_type="post", options={})
    desk.db.insert("targets", post_id=post, account_id=other, post_type="poll", options={"text": "{title}?", "answers": ["{game}", "no"]})
    desk.watcher.fire({"title": "t" * 140, "game": "Celeste"})
    whole, short, poll = desk.out
    assert whole["options"] == {} and whole["text"].endswith("t" * 140)
    assert short["options"]["text"] == "x" * 200 + " " + "t" * 60 + "…"
    assert poll["options"]["text"] == "t" * 140 + "?" and poll["options"]["answers"] == ["Celeste", "no"]
    account = desk.db.one("SELECT * FROM accounts WHERE id=?", other)
    assert not check_target(desk.db, {"text": whole["text"], "title": "", "link": "", "media": []}, account, "post", short["options"])["errors"]
    post = desk.arm("y" * 240 + " {game}")
    desk.db.insert("targets", post_id=post, account_id=other, post_type="post", options={})
    desk.watcher.fire({"game": "g" * 80})
    assert desk.out[-1]["options"]["text"] == "y" * 240 + " " + "g" * 24 + "…"
    post = desk.arm("Live: {title}. What next?")
    desk.db.insert("targets", post_id=post, account_id=other, post_type="poll", options={"answers": ["{game}", "Something else"]})
    desk.watcher.fire({"title": "A title", "game": "The Legend of Zelda: Tears of the Kingdom"})
    assert desk.out[-1]["options"] == {"text": "Live: A title. What next?", "answers": ["The Legend of Zelda: Tea…", "Something else"], "title": ""}


def test_the_script_and_its_key():
    text = script("http://192.168.1.5:8420", "cwk_abc-DEF_1")
    assert '"http://192.168.1.5:8420", "cwk_abc-DEF_1"' in text and "@KEY@" not in text and "--retry-connrefused" in text
    current.set("de")
    german = script("http://192.168.1.5:8420", "cwk_abc-DEF_1")
    current.set("en")
    assert '"Adresse von Castwerk"' in german and '"Schlüssel"' in german and "Tells Castwerk" not in german.split("local obs")[1]
    assert allowed("POST", "/api/live", "live") and not allowed("POST", "/api/posts", "live") and not allowed("GET", "/api/live", "live")
    assert allowed("POST", "/api/live") and not allowed("PUT", "/api/live") and not allowed("POST", "/api/live/twitch")
