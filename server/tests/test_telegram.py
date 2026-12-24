import json
import logging
import re
import traceback

import httpx
import pytest

from castwerk.compose import check_target
from castwerk.platforms.base import DriverError, File, NeedsLogin, Rejected, StopBeforeSending
from castwerk.platforms.telegram import PLATFORM, length, publish, verify

TOKEN = "123456789:AAExampleExampleExampleExample_-1234"
SECRETS = {"token": TOKEN, "chat": "@castwerk"}
CHANNEL = {"id": -1001234567890, "type": "channel", "title": "Kanal", "username": "castwerk"}


def form(request: httpx.Request) -> tuple[dict, dict]:
    """Split a request into its fields and its files."""
    if request.headers["content-type"] == "application/json":
        return json.loads(request.content), {}
    border = request.headers["content-type"].split("boundary=")[1].encode()
    fields, files = {}, {}
    for part in request.content.split(b"--" + border)[1:-1]:
        head, _, body = part.strip(b"\r\n").partition(b"\r\n\r\n")
        name = re.search(rb'name="([^"]+)"', head)[1].decode()
        if b"filename=" in head:
            files[name] = body
        else:
            fields[name] = body.decode()
    return fields, files


class Telegram:
    """Behaves like api.telegram.org as documented in Bot API 10.5, including its refusals."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict, dict]] = []
        self.chat, self.member = dict(CHANNEL), {"status": "administrator", "can_post_messages": True}
        self.fail: dict[int, httpx.Response | Exception] = {}  # number of the message -> what happens instead

    def __call__(self, request: httpx.Request) -> httpx.Response:
        _, bot, method = request.url.path.split("/")
        assert request.url.host == "api.telegram.org"
        if bot != f"bot{TOKEN}":
            return self.no(401, "Unauthorized")
        fields, files = form(request)
        if method == "getMe":
            return self.ok({"id": 99, "is_bot": True, "username": "castwerk_bot"})
        if str(fields.get("chat_id")) not in ("@castwerk", "-1001234567890"):
            return self.no(400, "Bad Request: chat not found")
        if method == "getChat":
            return self.ok(self.chat)
        if method == "getChatMember":
            return self.ok({"user": {"id": 99}, **self.member})
        if len(self.sent) in self.fail:
            answer = self.fail[len(self.sent)]
            if isinstance(answer, Exception):
                raise answer
            return answer
        if method == "sendMessage":
            if not 1 <= length(fields["text"]) <= 4096:
                return self.no(400, "Bad Request: message is too long")
        elif method == "sendMediaGroup":
            items = json.loads(fields["media"])
            assert 2 <= len(items) <= 10
            assert [f"attach://{name}" for name in files] == [item["media"] for item in items]
        elif method == "sendPoll":
            options = json.loads(fields["options"]) if files else fields["options"]
            if not all(1 <= length(option["text"]) <= 100 for option in options) or not 1 <= len(options) <= 12 or not 1 <= length(fields["question"]) <= 300:
                return self.no(400, "Bad Request: poll question length must not exceed 300")
            assert not files or json.loads(fields["media"])["media"] == "attach://file0" and list(files) == ["file0"]
        else:
            assert method in ("sendPhoto", "sendVideo")
            name = fields[method[4:].lower()]
            assert name.startswith("attach://") and files[name[9:]] and "media" not in fields
        if length(fields.get("caption", "")) > 1024:
            return self.no(400, "Bad Request: message caption is too long")
        self.sent.append((method, fields, files))
        message = {"message_id": 40 + len(self.sent), "chat": self.chat, **({"poll": {"id": "1"}} if method == "sendPoll" else {})}
        return self.ok([message, {**message, "message_id": 99}] if method == "sendMediaGroup" else message)

    @staticmethod
    def ok(result) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": result})

    @staticmethod
    def no(code: int, why: str, **more) -> httpx.Response:
        return httpx.Response(code, json={"ok": False, "error_code": code, "description": why, **more})


@pytest.fixture
def telegram(monkeypatch):
    server, real = Telegram(), httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **more: real(**more, transport=httpx.MockTransport(server)))
    return server


async def test_text_with_link(telegram, make_job):
    job = make_job("telegram", "message", "Heute live! 🎮", link="https://twitch.tv/me", secrets=SECRETS, options={"silent": True})
    result = await publish(job)
    assert result.url == "https://t.me/castwerk/41" and not result.warnings
    method, fields, _ = telegram.sent[0]
    assert method == "sendMessage" and fields["text"] == "Heute live! 🎮\nhttps://twitch.tv/me"
    assert fields["disable_notification"] is True and fields["link_preview_options"] == {"url": "https://twitch.tv/me"}
    assert job.state["committed"] == 1


async def test_options(telegram, make_job):
    await publish(make_job("telegram", "message", "a", secrets=SECRETS, options={"no_preview": True, "topic": "7"}))
    assert telegram.sent[0][1]["link_preview_options"] == {"is_disabled": True} and telegram.sent[0][1]["message_thread_id"] == 7


def check(text: str = "Hallo", link: str = "", **account) -> list[str]:
    account = {"id": 1, "platform": "telegram", "label": "Me", "status": "connected", "options": account}
    return check_target(None, {"title": "", "text": text, "link": link, "media": []}, account, "message", {})["errors"]


@pytest.mark.parametrize("topic, number", [
    ("17", 17), ("#17", 17), ("https://t.me/c/1234567890/17", 17), ("https://t.me/castwerk/17/", 17), ("t.me/c/1234567890/17/345", 17),
    ("https://t.me/c/1234567890/345?thread=17", 17), (" ", None), ("https://t.me/c/1234567890/1", None),
])
async def test_topic(telegram, make_job, topic, number):
    """The last two: no topic at all, and the topic “General”, which Telegram only knows without its number."""
    assert check(topic=topic) == []
    await publish(make_job("telegram", "message", "a", secrets=SECRETS, options={"topic": topic}))
    assert telegram.sent[0][1].get("message_thread_id") == number


@pytest.mark.parametrize("topic", ["News", "https://t.me/c/1234567890", "https://t.me/castwerk"])
async def test_a_topic_without_a_number_never_goes_to_general(telegram, make_job, topic):
    assert "no number of a topic" in " ".join(check(topic=topic))
    job = make_job("telegram", "message", "a", secrets=SECRETS, options={"topic": topic})
    with pytest.raises(Rejected, match="no number of a topic"):
        await publish(job)
    assert not telegram.sent and job.state["committed"] == 0


async def test_the_editor_counts_the_link(telegram, make_job):
    link = "https://twitch.tv/me"
    fits = "🎮" + "x" * (4096 - 3 - len(link))
    assert check(fits, link) == [] and check("x" * 4096) == []
    await publish(make_job("telegram", "message", fits, link=link, secrets=SECRETS))
    assert "1 characters too long" in check(fits + "x", link)[0]
    with pytest.raises(Rejected, match="too long"):
        await publish(make_job("telegram", "message", fits + "x", link=link, secrets=SECRETS))
    assert len(telegram.sent) == 1


async def test_nothing_is_read_after_the_commit(telegram, make_job, samples, monkeypatch):
    """Looking into a long video takes a while. Whoever stops Castwerk in this moment must not get an uncertain post."""
    states = []

    async def look(path):
        states.append(job.state["committed"])
        return {"width": 1, "height": 1, "duration": 1}

    monkeypatch.setattr("castwerk.platforms.telegram.probe", look)
    job = make_job("telegram", "message", "x" * 1025, [samples / "tall.mp4", samples / "wide.mp4"], secrets=SECRETS)
    await publish(job)
    assert states == [0, 0] and len(telegram.sent) == 2


@pytest.mark.parametrize("name, method, kind", [("wide.jpg", "sendPhoto", "photo"), ("tall.mp4", "sendVideo", "video")])
async def test_one_file(telegram, make_job, samples, name, method, kind):
    job = make_job("telegram", "message", "Hallo", [samples / name], secrets=SECRETS)
    assert (await publish(job)).url == "https://t.me/castwerk/41"
    sent, fields, files = telegram.sent[0]
    assert sent == method and fields[kind] == "attach://file0" and fields["caption"] == "Hallo"
    assert files["file0"] == (samples / name).read_bytes().strip(b"\r\n")
    if kind == "video":
        assert (fields["width"], fields["height"], fields["duration"]) == ("360", "640", "4") and fields["supports_streaming"] == "true"
    assert len(telegram.sent) == 1 and job.state["committed"] == 1


async def test_album(telegram, make_job, samples):
    job = make_job("telegram", "message", "Hallo", [samples / "wide.jpg", samples / "tall.mp4", samples / "square.png"], secrets=SECRETS)
    await publish(job)
    method, fields, files = telegram.sent[0]
    items = json.loads(fields["media"])
    assert method == "sendMediaGroup" and [item["type"] for item in items] == ["photo", "video", "photo"]
    assert items[0]["caption"] == "Hallo" and "caption" not in items[1] and len(files) == 3


async def test_long_text_follows_the_picture(telegram, make_job, samples):
    await publish(make_job("telegram", "message", "x" * 1025, [samples / "wide.jpg"], secrets=SECRETS))
    assert [method for method, _, _ in telegram.sent] == ["sendPhoto", "sendMessage"]
    assert "caption" not in telegram.sent[0][1] and len(telegram.sent[1][1]["text"]) == 1025


async def test_big_albums_are_split(telegram, make_job, tmp_path):
    files = []
    for number in range(3):
        path = tmp_path / f"{number}.jpg"
        with path.open("wb") as handle:
            handle.truncate(20 * 1024 * 1024)
        files.append(File(path, "image"))
    await publish(make_job("telegram", "message", "Hallo", files, secrets=SECRETS))
    assert [method for method, _, _ in telegram.sent] == ["sendMediaGroup", "sendPhoto"]
    assert "caption" not in telegram.sent[1][1]


async def test_private_channel(telegram, make_job):
    telegram.chat.pop("username")
    job = make_job("telegram", "message", "Hallo", secrets={**SECRETS, "chat": "https://t.me/c/1234567890/12"})
    assert (await publish(job)).url == "https://t.me/c/1234567890/41"


async def test_refused(telegram, make_job):
    telegram.fail[0] = telegram.no(400, "Bad Request: PHOTO_INVALID_DIMENSIONS")
    with pytest.raises(Rejected, match="PHOTO_INVALID"):
        await publish(make_job("telegram", "message", "Hallo", secrets=SECRETS))


@pytest.mark.parametrize("answer, error, text", [
    (Telegram.no(401, "Unauthorized"), NeedsLogin, "token"),
    (Telegram.no(403, "Forbidden: bot is not a member of the channel chat"), NeedsLogin, "may not post"),
    (Telegram.no(400, "Bad Request: need administrator rights in the channel chat"), NeedsLogin, "may not post"),
    (Telegram.no(400, "Bad Request: group chat was upgraded", parameters={"migrate_to_chat_id": -100555}), NeedsLogin, "-100555"),
    (Telegram.no(429, "Too Many Requests: retry after 35", parameters={"retry_after": 35}), DriverError, "35 seconds"),
    (httpx.ConnectError("refused"), DriverError, "cannot be reached"),
    (httpx.ConnectTimeout("slow"), DriverError, "cannot be reached"),
])
async def test_certainly_not_sent(telegram, make_job, answer, error, text):
    telegram.fail[0] = answer
    job = make_job("telegram", "message", "Hallo", secrets=SECRETS)
    with pytest.raises(error, match=text) as caught:
        await publish(job)
    assert job.state["committed"] == 0 and TOKEN not in str(caught.value)


@pytest.mark.parametrize("answer", [httpx.Response(502, text="Bad Gateway"), httpx.ReadTimeout("slow")])
async def test_unknown_outcome_stays_committed(telegram, make_job, answer):
    telegram.fail[0] = answer
    job = make_job("telegram", "message", "Hallo", secrets=SECRETS)
    with pytest.raises(RuntimeError) as caught:
        await publish(job)
    assert job.state["committed"] == 1 and TOKEN not in "".join(traceback.format_exception(caught.value))


async def test_second_message_fails(telegram, make_job, samples):
    telegram.fail[1] = telegram.no(429, "Too Many Requests")
    job = make_job("telegram", "message", "x" * 2000, [samples / "wide.jpg"], secrets=SECRETS)
    result = await publish(job)
    assert result.url and "first 1 of 2" in result.warnings[0] and job.state["committed"] == 1


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(telegram, make_job, samples, mode):
    job = make_job("telegram", "message", "Hallo", [samples / "wide.jpg"], mode=mode, secrets=SECRETS)
    with pytest.raises(StopBeforeSending):
        await publish(job)
    assert not telegram.sent and job.state["committed"] == 0


async def test_verify(telegram):
    assert await verify(SECRETS, {}) == "@castwerk"
    assert await verify({**SECRETS, "chat": "https://t.me/castwerk"}, {}) == "@castwerk"
    telegram.chat.pop("username")
    assert await verify({**SECRETS, "chat": "-1001234567890"}, {}) == "Kanal"
    telegram.member = {"status": "administrator", "can_post_messages": False}
    with pytest.raises(NeedsLogin, match="castwerk_bot an administrator"):
        await verify(SECRETS, {})
    telegram.chat["type"], telegram.member = "supergroup", {"status": "left"}
    with pytest.raises(NeedsLogin, match="to the group"):
        await verify(SECRETS, {})
    telegram.member = {"status": "member"}
    assert await verify(SECRETS, {}) == "Kanal"


@pytest.mark.parametrize("secrets, text", [
    ({**SECRETS, "token": "nonsense"}, "bot token"),
    ({**SECRETS, "token": TOKEN + "x"}, "does not accept"),
    ({**SECRETS, "chat": "https://t.me/+AbCdEf"}, "Invite links"),
    ({**SECRETS, "chat": "@nobody_here"}, "chat not found"),
])
async def test_wrong_credentials(telegram, secrets, text):
    with pytest.raises(NeedsLogin, match=text) as caught:
        await verify(secrets, {})
    assert TOKEN not in str(caught.value)


async def test_token_is_never_logged(telegram, caplog):
    with caplog.at_level(logging.DEBUG):
        await verify(SECRETS, {})
    assert TOKEN not in caplog.text


def test_length():
    assert length("ä🎉") == 3 and PLATFORM.text_length is length


def test_no_descriptions():
    assert PLATFORM.type("message").alt_text == ""  # the bot interface has no field for them


async def test_poll(telegram, make_job, samples):
    options = {"answers": ["Yes", "No"], "duration": "86400", "multiple": True, "below": "Tell me why.", "topic": "7"}
    result = await publish(make_job("telegram", "poll", "Stream on Friday?", secrets=SECRETS, link="https://twitch.tv/me", options=options))
    assert result.url == "https://t.me/castwerk/41" and not result.warnings
    method, fields, _ = telegram.sent[0]
    assert method == "sendPoll" and fields["question"] == "Stream on Friday?" and fields["options"] == [{"text": "Yes"}, {"text": "No"}]
    assert fields["description"] == "Tell me why.\nhttps://twitch.tv/me" and fields["open_period"] == 86400 and fields["allows_multiple_answers"] is True
    assert fields["message_thread_id"] == 7 and "is_anonymous" not in fields  # channels refuse polls that show names


@pytest.mark.parametrize(("name", "kind"), [("wide.jpg", "photo"), ("wide.mp4", "video")])
async def test_poll_with_a_file(telegram, make_job, samples, name, kind):
    await publish(make_job("telegram", "poll", "Which one?", [samples / name], secrets=SECRETS, options={"answers": ["A", "B", "C"]}))
    method, fields, files = telegram.sent[0]
    assert method == "sendPoll" and json.loads(fields["media"]) == {"type": kind, "media": "attach://file0"} and files["file0"] == (samples / name).read_bytes()
    assert [option["text"] for option in json.loads(fields["options"])] == ["A", "B", "C"] and "open_period" not in fields


def test_the_editor_checks_a_poll():
    account = {"id": 1, "platform": "telegram", "label": "Me", "status": "connected", "options": {}}
    post = {"title": "", "text": "x" * 300, "link": "https://example.com", "media": []}

    def errors(**options):
        return check_target(None, post, account, "poll", {"answers": ["a", "b"], **options})["errors"]

    assert errors(below="y" * 1004) == [] and "1 characters too long" in errors(below="y" * 1005)[0]
