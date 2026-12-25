import json
import re

import httpx
import pytest

from castwerk.compose import check_target
from castwerk.media import MB
from castwerk.platforms.base import DriverError, File, NeedsLogin, Rejected, StopBeforeSending
from castwerk.platforms.discord import PLATFORM, publish, verify

SECRETS = {"webhook": "https://discord.com/api/webhooks/11/secret-Token_1"}


class Discord:
    """A webhook as described in the documentation of Discord, in a text channel or in a forum."""

    def __init__(self) -> None:
        self.sent: list[tuple[dict, dict, dict]] = []  # query, message, files
        self.threads: list[str] = []
        self.fail: dict[int, httpx.Response | Exception] = {}  # number of the message -> what happens instead
        self.forum, self.gone = False, False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "discord.com" and request.url.path == "/api/v10/webhooks/11/secret-Token_1"
        if self.gone:
            return self.no(404, "Unknown Webhook")
        if request.method == "GET":
            return httpx.Response(200, json={"id": "11", "name": "Castwerk", "guild_id": "77", "channel_id": "88"})
        if len(self.sent) in self.fail:
            answer = self.fail[len(self.sent)]
            if isinstance(answer, Exception):
                raise answer
            return answer
        query, body, files = dict(request.url.params), request.content, {}
        if request.headers["content-type"].startswith("multipart/"):
            assert len(body) <= 25 * MB
            files = {name.decode(): file for name, file in re.findall(rb'name="files\[(\d+)\]"; filename="([^"]+)"', body)}
            body = re.search(rb'name="payload_json"\r\n\r\n(.*?)\r\n--', body, re.S)[1]
        message = json.loads(body)
        assert query["wait"] == "true" and [str(item["id"]) for item in message.get("attachments", [])] == list(files)
        if len(message["content"]) > 2000:
            return self.no(400, "Invalid Form Body")
        channel = "88"
        if self.forum:
            if ("thread_name" in message) == ("thread_id" in query):
                return self.no(400, "Webhooks posted to forum channels must have a thread_name or thread_id")
            if "thread_name" in message:
                self.threads.append(message["thread_name"])
            channel = query.get("thread_id") or f"99{len(self.threads)}"
        self.sent.append((query, message, files))
        return httpx.Response(200, json={"id": str(500 + len(self.sent)), "channel_id": channel, **({"poll": message["poll"]} if "poll" in message else {})})

    @staticmethod
    def no(code: int, why: str) -> httpx.Response:
        return httpx.Response(code, json={"message": why, "code": 0})


@pytest.fixture
def discord(monkeypatch):
    server, real = Discord(), httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **more: real(**more, transport=httpx.MockTransport(server)))
    return server


@pytest.fixture
def big(tmp_path):
    """Pictures of 9 MB, so that two fit into one request."""
    files = []
    for number in range(5):
        path = tmp_path / f"{number}.jpg"
        with path.open("wb") as handle:
            handle.truncate(9 * MB)
        files.append(File(path, "image", f"Bild {number}"))
    return files


def check(text: str, link: str = "", **options) -> list[str]:
    account = {"id": 1, "platform": "discord", "label": "Me", "status": "connected", "options": {}}
    return check_target(None, {"title": "", "text": text, "link": link, "media": []}, account, "message", options)["errors"]


async def test_text_with_link(discord, make_job):
    job = make_job("discord", "message", "Live @everyone", link="https://twitch.tv/me", secrets=SECRETS, options={"everyone": True})
    result = await publish(job)
    assert result.url == "https://discord.com/channels/77/88/501" and not result.warnings
    _, message, _ = discord.sent[0]
    assert message["content"] == "Live @everyone\nhttps://twitch.tv/me" and message["allowed_mentions"] == {"parse": ["everyone"]}
    assert "thread_name" not in message and job.state["committed"] == 1


async def test_files_are_split_into_messages(discord, make_job, big):
    job = make_job("discord", "message", "Hallo", big, secrets=SECRETS)
    assert not (await publish(job)).warnings
    assert [list(files.values()) for _, _, files in discord.sent] == [[b"0.jpg", b"1.jpg"], [b"2.jpg", b"3.jpg"], [b"4.jpg"]]
    assert [message["content"] for _, message, _ in discord.sent] == ["Hallo", "", ""] and not any("thread_id" in query for query, _, _ in discord.sent)
    assert discord.sent[1][1]["attachments"] == [{"id": 0, "description": "Bild 2"}, {"id": 1, "description": "Bild 3"}]


async def test_a_forum_gets_one_post(discord, make_job, big):
    discord.forum = True
    result = await publish(make_job("discord", "message", "Hallo", big, secrets=SECRETS, options={"thread": "Neues Video"}))
    assert discord.threads == ["Neues Video"] and len(discord.sent) == 3
    assert [query.get("thread_id") for query, _, _ in discord.sent] == [None, "991", "991"]
    assert result.url == "https://discord.com/channels/77/991/501" and not result.warnings


def test_a_file_fits_a_server_without_boosts():
    rule = PLATFORM.type("message").rule
    assert rule.video_mb == rule.image_mb == 20


async def test_the_editor_counts_the_link(discord, make_job):
    link = "https://twitch.tv/me"
    fits = "x" * (2000 - 1 - len(link))
    assert check(fits, link) == [] and check("x" * 2000) == []
    await publish(make_job("discord", "message", fits, link=link, secrets=SECRETS))
    assert "1 characters too long" in check(fits + "x", link)[0]
    job = make_job("discord", "message", fits + "x", link=link, secrets=SECRETS)
    with pytest.raises(Rejected, match="too long"):
        await publish(job)
    assert len(discord.sent) == 1 and job.state["committed"] == 0


@pytest.mark.parametrize("answer, error, text", [
    (Discord.no(429, "You are being rate limited."), DriverError, "break"), (Discord.no(404, "Unknown Webhook"), NeedsLogin, "does not exist"),
    (httpx.ConnectError("refused"), DriverError, "cannot be reached"), (httpx.ConnectTimeout("slow"), DriverError, "cannot be reached"),
])
async def test_certainly_not_sent(discord, make_job, answer, error, text):
    discord.fail[0] = answer
    job = make_job("discord", "message", "Hallo", secrets=SECRETS)
    with pytest.raises(error, match=text) as caught:
        await publish(job)
    assert not isinstance(caught.value, Rejected) and job.state["committed"] == 0


@pytest.mark.parametrize("answer", [
    httpx.Response(500), httpx.Response(502, text="Bad Gateway"), httpx.Response(503), httpx.ReadTimeout("slow"), httpx.RemoteProtocolError("gone"), httpx.Response(204),
])
async def test_unknown_outcome_stays_committed(discord, make_job, answer):
    """A second try could post the message twice, so the scheduler must not get a DriverError here."""
    discord.fail[0] = answer
    job = make_job("discord", "message", "Hallo", secrets=SECRETS)
    with pytest.raises(RuntimeError, match="Discord"):
        await publish(job)
    assert job.state["committed"] == 1


@pytest.mark.parametrize("answer, text", [
    (Discord.no(400, "Message was blocked by automatic moderation"), "automatic moderation"), (Discord.no(403, "Missing Permissions"), "Permissions"),
    (httpx.Response(413), "too big"),
])
async def test_refused(discord, make_job, answer, text):
    discord.fail[0] = answer
    with pytest.raises(Rejected, match=text):
        await publish(make_job("discord", "message", "Hallo", secrets=SECRETS))


@pytest.mark.parametrize("answer", [httpx.Response(502), Discord.no(429, ""), httpx.ReadTimeout("slow"), httpx.ConnectError("gone")])
async def test_second_message_fails(discord, make_job, big, answer):
    discord.fail[1] = answer
    job = make_job("discord", "message", "Hallo", big, secrets=SECRETS)
    result = await publish(job)
    assert result.url.endswith("/501") and "first 1 of 3" in result.warnings[0] and job.state["committed"] == 1 and len(discord.sent) == 1


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(discord, make_job, samples, mode):
    job = make_job("discord", "message", "Hallo", [samples / "wide.jpg"], mode=mode, secrets=SECRETS)
    with pytest.raises(StopBeforeSending):
        await publish(job)
    assert not discord.sent and job.state["committed"] == 0


async def test_wrong_webhook(discord, make_job):
    assert await verify(SECRETS, {}) == "Castwerk"
    with pytest.raises(NeedsLogin, match="not a Discord webhook"):
        await verify({"webhook": "https://example.com/api/webhooks/1/x"}, {})
    discord.gone = True
    with pytest.raises(NeedsLogin, match="does not exist"):
        await verify(SECRETS, {})
    job = make_job("discord", "message", "Hallo", secrets=SECRETS)
    with pytest.raises(NeedsLogin, match="does not exist"):
        await publish(job)
    assert job.state["committed"] == 0


async def test_poll(discord, make_job):
    options = {"answers": ["Yes", " No ", "", "Maybe"], "duration": "168", "multiple": True}
    result = await publish(make_job("discord", "poll", "Stream on Friday?", secrets=SECRETS, link="https://twitch.tv/me", options=options))
    assert result.url == "https://discord.com/channels/77/88/501" and not result.warnings
    [(_query, message, _files)] = discord.sent
    assert message["content"] == "https://twitch.tv/me" and "attachments" not in message
    assert message["poll"] == {
        "question": {"text": "Stream on Friday?"}, "answers": [{"poll_media": {"text": answer}} for answer in ("Yes", "No", "Maybe")],
        "duration": 168, "allow_multiselect": True,
    }


async def test_a_poll_that_discord_would_refuse(discord, make_job):
    for text, answers in (("x" * 301, ["a", "b"]), ("Hi", []), ("Hi", ["x" * 56]), ("Hi", [str(number) for number in range(11)]), ("", ["a", "b"])):
        with pytest.raises(Rejected, match="takes a question"):
            await publish(make_job("discord", "poll", text, secrets=SECRETS, options={"answers": answers}))
    assert not discord.sent


async def test_the_reason_inside_an_invalid_form(discord, make_job):
    inner = {"poll": {"answers": {"0": {"poll_media": {"text": {"_errors": [{"code": "BASE_TYPE_MAX_LENGTH", "message": "Must be 55 or fewer in length."}]}}}}}}
    discord.fail[0] = httpx.Response(400, json={"code": 50035, "message": "Invalid Form Body", "errors": inner})
    with pytest.raises(Rejected, match="Must be 55 or fewer"):
        await publish(make_job("discord", "poll", "Hi", secrets=SECRETS, options={"answers": ["a", "b"]}))
