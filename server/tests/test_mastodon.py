import json
import re

import httpx
import pytest

from castwerk.compose import check_target
from castwerk.platforms import mastodon
from castwerk.platforms.base import DriverError, File, NeedsLogin, Rejected, StopBeforeSending
from castwerk.platforms.mastodon import longest_part, publish, verify, weighted_length

SECRETS = {"server": "mastodon.example", "token": "secret"}


class Mastodon:
    """A server as described in the Mastodon documentation of version 4.5."""

    def __init__(self) -> None:
        self.posts: list[dict] = []
        self.keys: dict[str, dict] = {}
        self.media: dict[str, dict] = {}
        self.fail: list = []  # what happens to the next posts instead
        self.processing = 2  # how often a video is still being processed
        self.broken_video = False
        self.no_polls = False
        self.busy = 0  # the status when the server has no time to name its limits
        self.about = {
            "source_url": "https://github.com/mastodon/mastodon",
            "configuration": {
                "statuses": {"max_characters": 500, "max_media_attachments": 4, "characters_reserved_per_url": 23},
                "media_attachments": {"description_limit": 1500, "image_size_limit": 16777216, "video_size_limit": 103809024},
            },
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "moved.example":
            return httpx.Response(301, headers={"location": "https://social.example/api"})
        assert str(request.url).startswith("https://mastodon.example/api/")
        path = request.url.path
        if path == "/api/v2/instance" and self.busy:
            return httpx.Response(self.busy, json={"error": "later"})
        if path == "/api/v2/instance":
            return httpx.Response(200, json=self.about) if self.about else httpx.Response(404, json={"error": "Record not found"})
        if request.headers["authorization"] != "Bearer secret":
            return httpx.Response(401, json={"error": "The access token is invalid"})
        if path == "/api/v1/accounts/verify_credentials":
            return httpx.Response(200, json={"id": "1", "username": "me", "acct": "me"})
        if path == "/api/v2/media":
            return self.upload(request)
        if path.startswith("/api/v1/media/"):
            number = path.rsplit("/", 1)[1]
            if self.broken_video:
                return httpx.Response(422, json={"error": "Error processing thumbnail for uploaded media"})
            self.processing -= 1
            self.media[number]["ready"] = self.processing <= 0
            return httpx.Response(200 if self.processing <= 0 else 206, json={"id": number, "url": None})
        assert path == "/api/v1/statuses" and request.method == "POST"
        return self.post(json.loads(request.content), request.headers["idempotency-key"])

    def upload(self, request: httpx.Request) -> httpx.Response:
        head = request.content[:600]
        video = b"Content-Type: video/mp4" in request.content
        assert video or re.search(rb"Content-Type: image/(jpeg|png)", request.content)
        found = re.search(rb'name="description"\r\n\r\n([^\r]+)', head)
        number = str(len(self.media) + 1)
        self.media[number] = {"ready": not video, "alt": found[1].decode() if found else "", "video": video}
        return httpx.Response(202 if video else 200, json={"id": number, "url": None if video else "https://files/x"})

    def post(self, status: dict, key: str) -> httpx.Response:
        answer = self.fail.pop(0) if self.fail else None
        if answer is None or getattr(answer, "stored", False):
            if key not in self.keys:
                media = [self.media[number] for number in status.get("media_ids", [])]
                if status.get("poll") and media and self.about.get("api_versions", {}).get("mastodon", 0) < 10:
                    return httpx.Response(422, json={"error": "Cannot attach more than 4 files"})
                if not all(item["ready"] for item in media):
                    return httpx.Response(422, json={"error": "Cannot attach files that have not finished processing. Try again in a moment!"})
                if len(media) > 4 or len(media) > 1 and any(item["video"] for item in media):
                    return httpx.Response(422, json={"error": "Cannot attach a video to a post that already contains images"})
                if not status.get("status") and not media:
                    return httpx.Response(422, json={"error": "Validation failed: Text can't be blank"})
                number = str(100 + len(self.posts))
                self.posts.append(status)
                self.keys[key] = {"id": number, "url": f"https://mastodon.example/@me/{number}", "poll": None if self.no_polls else status.get("poll")}
        if isinstance(answer, Exception):
            raise answer
        return answer or httpx.Response(200, json=self.keys[key])


@pytest.fixture
def server(monkeypatch):
    fake, real = Mastodon(), httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **more: real(**more, transport=httpx.MockTransport(fake)))
    monkeypatch.setattr(mastodon, "PAUSE", 0)
    return fake


def test_length():
    assert weighted_length("see https://example.com/a/very/long/path?with=query") == 4 + 23
    assert weighted_length("Hallo @me@mastodon.example!") == len("Hallo @me!")
    assert weighted_length("👨‍👩‍👧‍👦") == 1
    assert weighted_length("(https://example.com/a/b), #ad") == 1 + 23 + 2 + 4  # the brackets of the sentence count on their own
    assert weighted_length("https://en.wikipedia.org/wiki/A_(b)") == 23
    assert longest_part("one\n---\nthree") == 5


async def test_text_with_options(server, make_job):
    options = {"visibility": "unlisted", "warning": "Spoiler", "sensitive": True, "language": "de"}
    job = make_job("mastodon", "post", "Heute live! 🎮", link="https://twitch.tv/me", secrets=SECRETS, options=options)
    result = await publish(job)
    assert result.url == "https://mastodon.example/@me/100" and not result.warnings
    assert server.posts == [{
        "status": "Heute live! 🎮\nhttps://twitch.tv/me", "visibility": "unlisted", "sensitive": True, "spoiler_text": "Spoiler", "language": "de",
    }]
    assert job.state["committed"] == 1


def check(text: str, link: str = "", options: dict | None = None, **account) -> list[str]:
    account = {"id": 1, "platform": "mastodon", "label": "Me", "status": "connected", "options": account}
    return check_target(None, {"title": "", "text": text, "link": link, "media": []}, account, "post", options or {})["errors"]


@pytest.mark.parametrize("text, link, options", [
    ("x" * (500 - 1 - 23), "https://twitch.tv/me", {}), ("x" * 490, "", {"warning": "Spoiler: 🎮"}), ("x" * 466, "https://twitch.tv/me", {"warning": "Spoiler: 🎮"}),
    ("x" * 490 + "\n---\n" + "x" * 466, "https://twitch.tv/me", {"warning": "Spoiler: 🎮"}),
])
async def test_the_editor_counts_what_the_server_counts(server, make_job, text, link, options):
    assert check(text, link, options) == []
    assert (await publish(make_job("mastodon", "post", text, link=link, secrets=SECRETS, options=options))).url
    before = len(server.posts)
    assert "1 characters too long" in check(text + "x", link, options)[0] and check(text + "x", link, options, max_text="501") == []
    job = make_job("mastodon", "post", text + "x", link=link, secrets=SECRETS, options=options)
    with pytest.raises(Rejected, match="longer than the 500 characters"):
        await publish(job)
    assert len(server.posts) == before and job.state["committed"] == 0


async def test_images(server, make_job, samples):
    await publish(make_job("mastodon", "post", "Hallo", [File(samples / "wide.jpg", "image", "Testbild"), samples / "square.png"], secrets=SECRETS))
    assert server.posts[0]["media_ids"] == ["1", "2"] and server.media["1"]["alt"] == "Testbild" and server.posts[0]["visibility"] == "public"


async def test_video_is_processed_first(server, make_job, samples):
    job = make_job("mastodon", "post", "", [samples / "tall.mp4"], secrets=SECRETS)
    assert (await publish(job)).url
    assert server.posts[0]["media_ids"] == ["1"] and server.media["1"]["ready"] and job.state["committed"] == 1


async def test_a_video_takes_a_description(server, make_job, samples):
    await publish(make_job("mastodon", "post", "", [File(samples / "tall.mp4", "video", "Ein Clip")], secrets=SECRETS))
    assert server.media["1"]["alt"] == "Ein Clip" and mastodon.PLATFORM.type("post").alt_text == "all"


async def test_thread(server, make_job, samples):
    result = await publish(make_job("mastodon", "post", "Eins\n---\nZwei\n---\nDrei", [samples / "wide.jpg"], secrets=SECRETS))
    assert [post["status"] for post in server.posts] == ["Eins", "Zwei", "Drei"]
    assert [post.get("in_reply_to_id") for post in server.posts] == [None, "100", "101"] and "media_ids" not in server.posts[1]
    assert result.url.endswith("/100")


async def test_thread_stops_in_the_middle(server, make_job):
    server.fail = [None, httpx.Response(429, json={"error": "Too many requests"})]
    job = make_job("mastodon", "post", "Eins\n---\nZwei", secrets=SECRETS)
    result = await publish(job)
    assert result.url and "first 1 of 2" in result.warnings[0] and job.state["committed"] == 1


async def test_limits_of_the_server(server, make_job, samples):
    server.about["configuration"]["statuses"]["max_characters"] = 5
    with pytest.raises(Rejected, match="5 characters"):
        await publish(make_job("mastodon", "post", "Hallo!", secrets=SECRETS))
    server.about["configuration"]["media_attachments"]["image_size_limit"] = 10
    with pytest.raises(Rejected, match="takes images up to"):
        await publish(make_job("mastodon", "post", "Hallo", [samples / "wide.jpg"], secrets=SECRETS))
    server.about = None  # an old or compatible server: the usual limits count
    assert (await publish(make_job("mastodon", "post", "Hallo!", secrets=SECRETS))).url


async def test_the_limit_of_the_account_counts_when_the_server_names_none(server, make_job):
    long = {"text": "x" * 1000, "secrets": SECRETS, "options": {"max_text": "5000"}}
    for status in (429, 503):
        server.busy = status
        with pytest.raises(DriverError) as error:
            await publish(make_job("mastodon", "post", **long))
        assert error.value.retry and not server.posts  # it is tried again later
    server.busy, server.about = 0, None
    assert (await publish(make_job("mastodon", "post", **long))).url


async def test_refused_media(server, make_job, samples):
    with pytest.raises(Rejected, match="either images or one video"):
        await publish(make_job("mastodon", "post", "Hallo", [samples / "tall.mp4", samples / "wide.jpg"], secrets=SECRETS))
    server.broken_video = True
    with pytest.raises(Rejected, match="Error processing"):
        await publish(make_job("mastodon", "post", "Hallo", [samples / "tall.mp4"], secrets=SECRETS))
    assert not server.posts


async def test_refused(server, make_job):
    with pytest.raises(Rejected, match="can't be blank"):
        await publish(make_job("mastodon", "post", "", secrets=SECRETS))


@pytest.mark.parametrize("answer, error", [
    (httpx.Response(429, json={"error": "Too many requests"}), DriverError), (httpx.Response(401, json={"error": "The access token was revoked"}), NeedsLogin),
    (httpx.Response(403, json={"error": "This action is outside the authorized scopes"}), NeedsLogin), (httpx.ConnectError("refused"), DriverError),
])
async def test_certainly_not_sent(server, make_job, answer, error):
    server.fail = [answer]
    job = make_job("mastodon", "post", "Hallo", secrets=SECRETS)
    with pytest.raises(error) as caught:
        await publish(job)
    assert not isinstance(caught.value, Rejected) and job.state["committed"] == 0 and not server.posts


@pytest.mark.parametrize("answer", [httpx.Response(503), httpx.ReadTimeout("slow")])
@pytest.mark.parametrize("stored", [True, False])
async def test_lost_answer_never_posts_twice(server, make_job, answer, stored):
    answer.stored = stored
    server.fail = [answer]
    job = make_job("mastodon", "post", "Hallo", secrets=SECRETS)
    assert (await publish(job)).url.endswith("/100")
    assert len(server.posts) == 1 and job.state["committed"] == 1


@pytest.mark.parametrize("second", [httpx.Response(503), httpx.Response(429), httpx.ConnectError("gone")])
async def test_two_lost_answers_stay_open(server, make_job, second):
    server.fail = [httpx.ReadTimeout("slow"), second]
    job = make_job("mastodon", "post", "Hallo", secrets=SECRETS)
    with pytest.raises(RuntimeError, match="did not confirm"):
        await publish(job)
    assert job.state["committed"] == 1


async def test_other_servers_are_not_asked_twice(server, make_job):
    server.about["source_url"] = "https://codeberg.org/superseriousbusiness/gotosocial"
    server.fail = [httpx.ReadTimeout("slow")]
    with pytest.raises(RuntimeError, match="did not confirm"):
        await publish(make_job("mastodon", "post", "Hallo", secrets=SECRETS))
    assert not server.posts and not server.fail


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(server, make_job, samples, mode):
    job = make_job("mastodon", "post", "Hallo", [samples / "wide.jpg"], mode=mode, secrets=SECRETS)
    with pytest.raises(StopBeforeSending):
        await publish(job)
    assert not server.posts and job.state["committed"] == 0


@pytest.mark.parametrize("address", ["mastodon.example", "https://mastodon.example/", "@me@mastodon.example", "https://mastodon.example/@me"])
async def test_verify(server, address):
    assert await verify({**SECRETS, "server": address}, {}) == "@me@mastodon.example"


async def test_wrong_credentials(server, make_job):
    with pytest.raises(NeedsLogin, match="access token"):
        await verify({**SECRETS, "token": "wrong"}, {})
    with pytest.raises(NeedsLogin, match="access token"):
        await publish(make_job("mastodon", "post", "Hallo", secrets={**SECRETS, "token": "wrong"}))
    with pytest.raises(NeedsLogin, match="another address: social.example"):
        await verify({**SECRETS, "server": "moved.example"}, {})
    with pytest.raises(NeedsLogin, match="not the address"):
        await verify({**SECRETS, "server": "ftp://x"}, {})


async def test_poll(server, make_job):
    options = {"answers": "Yes\nNo", "duration": "3600", "multiple": True, "warning": "Spoiler"}
    result = await publish(make_job("mastodon", "poll", "Stream on Friday?", secrets=SECRETS, options=options))
    assert result.url
    [status] = server.posts
    assert status["poll"] == {"options": ["Yes", "No"], "expires_in": 3600, "multiple": True, "hide_totals": False}
    assert status["status"] == "Stream on Friday?" and status["spoiler_text"] == "Spoiler" and "media_ids" not in status


async def test_the_server_decides_about_polls(server, make_job):
    server.about["configuration"]["polls"] = {"max_options": 5, "max_characters_per_option": 100, "min_expiration": 300, "max_expiration": 86400}
    await publish(make_job("mastodon", "poll", "Hi", secrets=SECRETS, options={"answers": ["x" * 100, "b", "c", "d", "e"]}))
    for options, words in (
        ({"answers": list("abcdef")}, "2 to 5 answers"), ({"answers": ["a", "x" * 101]}, "100 characters"),
        ({"answers": ["a", "b"], "duration": "604800"}, "of this length"),
    ):
        with pytest.raises(Rejected, match=words):
            await publish(make_job("mastodon", "poll", "Hi", secrets=SECRETS, options=options))
    assert len(server.posts) == 1


async def test_files_in_a_poll(server, make_job, samples):
    def poll():
        return make_job("mastodon", "poll", "Which one?", [samples / "wide.jpg"], secrets=SECRETS, options={"answers": ["A", "B"]})

    with pytest.raises(Rejected, match="no files together with a poll"):
        await publish(poll())
    assert not server.posts and not server.media
    server.about["api_versions"] = {"mastodon": 10}
    await publish(poll())
    assert server.posts[0]["poll"]["options"] == ["A", "B"] and server.posts[0]["media_ids"] == ["1"]


async def test_a_server_without_polls(server, make_job):
    job = make_job("mastodon", "poll", "Hi", secrets=SECRETS, options={"answers": ["a", "b"]})
    server.no_polls = True  # it drops what it does not know
    assert "left the poll out" in (await publish(job)).warnings[0]
    server.about["configuration"]["polls"] = {"max_options": 0}
    with pytest.raises(Rejected, match="has no polls"):
        await publish(job)
