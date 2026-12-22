import json
import re
import socket

import httpx
import pytest

from castwerk.compose import check_target
from castwerk.platforms import bluesky
from castwerk.platforms.base import DriverError, File, NeedsLogin, Rejected, StopBeforeSending
from castwerk.platforms.bluesky import graphemes, publish, rich, text_length, verify

SECRETS = {"handle": "\u202a@Me.bsky.social", "password": "abcd-efgh-ijkl-mnop"}
DID = "did:plc:me"
PDS = "morel.us-east.host.bsky.network"
ADDRESSES = {"example.com": "93.184.216.34", "cdn.example.com": "93.184.216.35", "nas.example.com": "192.168.1.5", "meta.example.com": "169.254.169.254",
             "v6.example.com": "::ffff:10.0.0.1", "loop.example.com": "127.0.0.1", "hop.example.com": "93.184.216.36"}
PAGE = """<html><head><meta charset="utf-8"><title>Plain title</title><meta property="og:title" content="Gr&uuml;ner &amp; blauer Stream">
<meta property="og:description" content="Jeden Abend"><meta property="og:image" content="//cdn.example.com/p.jpg"></head><body>…</body></html>"""


class Bluesky:
    """bsky.social, the server of the account, video.bsky.app and a small web, as strict as the lexicons."""

    def __init__(self, picture: bytes) -> None:
        self.posts: dict[str, dict] = {}
        self.blobs: dict[str, tuple[str, int]] = {}
        self.calls: list[str] = []
        self.picture = picture
        self.fail: list = []  # what happens to the next posts instead
        self.active, self.can_upload = True, True
        self.job_states = ["JOB_STATE_CREATED", "JOB_STATE_ENCODING", "JOB_STATE_COMPLETED"]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host, name = request.headers["host"], request.url.path.removeprefix("/xrpc/")
        self.calls.append(f"{host} {name}")
        query = dict(request.url.params)
        if not request.url.path.startswith("/xrpc/"):
            return self.web(request, host)
        if name == "com.atproto.server.createSession":
            assert host == "bsky.social"
            body = json.loads(request.content)
            if body != {"identifier": "me.bsky.social", "password": "abcd-efgh-ijkl-mnop"}:
                return self.no(401, "AuthenticationRequired", "Invalid identifier or password")
            document = {"id": DID, "service": [{"id": "#atproto_pds", "type": "AtprotoPersonalDataServer", "serviceEndpoint": f"https://{PDS}"}]}
            return self.ok({"did": DID, "handle": "me.bsky.social", "accessJwt": "access", "didDoc": document, "active": self.active, "status": "suspended"})
        if host == "video.bsky.app":
            return self.video(request, name, query)
        assert host == PDS, "the account does not live here"
        if request.headers.get("authorization") != "Bearer access":
            return self.no(401, "AuthMissing", "")
        if name == "com.atproto.repo.uploadBlob":
            assert len(request.content) <= 2_000_000
            return self.ok({"blob": self.blob(request.headers["content-type"], len(request.content))})
        if name == "com.atproto.identity.resolveHandle":
            return self.ok({"did": "did:plc:friend"}) if query["handle"] == "friend.bsky.social" else self.no(400, "InvalidRequest", "Unable to resolve handle")
        if name == "com.atproto.server.getServiceAuth":
            assert query["exp"].isdigit()
            return self.ok({"token": f"{query['aud']}|{query['lxm']}"})
        if name == "com.atproto.repo.getRecord":
            if query["rkey"] not in self.posts:
                return self.no(400, "RecordNotFound", "")
            return self.ok({"uri": f"at://{DID}/app.bsky.feed.post/{query['rkey']}", "cid": f"cid-{query['rkey']}"})
        assert name == "com.atproto.repo.createRecord"
        body = json.loads(request.content)
        assert body["repo"] == DID and body["collection"] == "app.bsky.feed.post" and re.fullmatch("[234567a-j][2-7a-z]{12}", body["rkey"])
        answer = self.fail.pop(0) if self.fail else None
        if answer is None or getattr(answer, "stored", False):
            self.check(body["record"])
            self.posts[body["rkey"]] = body["record"]
        if isinstance(answer, Exception):
            raise answer
        return answer or self.ok({"uri": f"at://{DID}/app.bsky.feed.post/{body['rkey']}", "cid": f"cid-{body['rkey']}"})

    def check(self, record: dict) -> None:
        assert record["$type"] == "app.bsky.feed.post" and len(record["text"].encode()) <= 3000 and graphemes(record["text"]) <= 300
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", record["createdAt"])
        embed = record.get("embed", {"$type": ""})
        kind = embed["$type"].removeprefix("app.bsky.embed.")
        assert kind in ("", "images", "gallery", "video", "external")
        if kind in ("images", "gallery"):
            items = embed["images" if kind == "images" else "items"]
            assert len(items) <= (4 if kind == "images" else 20)
            for item in items:
                assert item["image"]["ref"]["$link"] in self.blobs and isinstance(item["alt"], str) and item["aspectRatio"]["width"] > 0
                assert kind == "images" or item["$type"] == "app.bsky.embed.gallery#image"
        if kind == "video":
            assert embed["video"]["mimeType"] == "video/mp4"
        if kind == "external":
            assert set(embed["external"]) >= {"uri", "title", "description"} and embed["external"]["uri"].startswith("http")

    def blob(self, mime: str, size: int) -> dict:
        self.blobs[f"blob{len(self.blobs)}"] = (mime, size)
        return {"$type": "blob", "ref": {"$link": f"blob{len(self.blobs) - 1}"}, "mimeType": mime, "size": size}

    def video(self, request: httpx.Request, name: str, query: dict) -> httpx.Response:
        token = request.headers.get("authorization", "")
        if name == "app.bsky.video.getUploadLimits":
            assert token == "Bearer did:web:video.bsky.app|app.bsky.video.getUploadLimits"
            return self.ok({"canUpload": self.can_upload, "message": "" if self.can_upload else "Daily limit reached"})
        if name == "app.bsky.video.uploadVideo":
            assert token == f"Bearer did:web:{PDS}|com.atproto.repo.uploadBlob" and query["did"] == DID and query["name"].endswith(".mp4")
            assert request.headers["content-type"] == "video/mp4" and int(request.headers["content-length"]) == len(request.content)
            assert "transfer-encoding" not in request.headers
            return self.ok({"jobId": "job1", "did": DID, "state": "JOB_STATE_CREATED"})
        assert name == "app.bsky.video.getJobStatus" and query["jobId"] == "job1"
        state = self.job_states.pop(0)
        status = {"jobId": "job1", "did": DID, "state": state}
        if state == "JOB_STATE_COMPLETED":
            status["blob"] = self.blob("video/mp4", 1000)
        if state == "JOB_STATE_FAILED":
            status["message"] = "Video is broken"
        return self.ok({"jobStatus": status})

    def web(self, request: httpx.Request, host: str) -> httpx.Response:
        assert request.url.host == ADDRESSES[host], "called by name instead of by the checked number"
        assert request.extensions["sni_hostname"] == host and "authorization" not in request.headers
        path = request.url.path
        if path == "/p.jpg":
            return httpx.Response(200, content=self.picture, headers={"content-type": "image/jpeg"})
        if path.startswith("/to/"):
            return httpx.Response(302, headers={"location": f"http://{path[4:]}/admin"})
        if path == "/loop":
            return httpx.Response(302, headers={"location": "/loop"})
        if path == "/huge":
            return httpx.Response(200, content=PAGE.encode() + b" " * 5_000_000, headers={"content-type": "text/html"})
        if path == "/broken":
            return httpx.Response(200, content=b"<![broken<title", headers={"content-type": "text/html"})
        if path == "/missing":
            return httpx.Response(404)
        return httpx.Response(200, content=PAGE.encode(), headers={"content-type": "text/html; charset=utf-8"})

    @staticmethod
    def ok(data: dict) -> httpx.Response:
        return httpx.Response(200, json=data)

    @staticmethod
    def no(code: int, error: str, message: str) -> httpx.Response:
        return httpx.Response(code, json={"error": error, "message": message})


@pytest.fixture
def sky(monkeypatch, samples):
    server, real = Bluesky((samples / "wide.jpg").read_bytes()), httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **more: real(**more, transport=httpx.MockTransport(server)))
    monkeypatch.setattr(bluesky, "PAUSE", 0)

    def resolve(host, port, *_args, **_more):
        if host not in ADDRESSES:
            raise socket.gaierror("unknown")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ADDRESSES[host], port))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return server


def features(record: dict) -> list[tuple[str, str]]:
    raw = record["text"].encode()
    return [
        (raw[f["index"]["byteStart"]:f["index"]["byteEnd"]].decode(), next(v for k, v in f["features"][0].items() if k != "$type")) for f in record.get("facets", [])
    ]


@pytest.mark.parametrize("text, count", [
    ("", 0), ("Grüße", 5), ("Gru\u0308ße", 5), ("👨‍👩‍👧‍👦", 1), ("👍🏽", 1), ("🇩🇪🇦🇹", 2), ("❤️‍🔥", 1), ("1️⃣", 1),
    ("🏴\U000e0067\U000e0062\U000e007f", 1), ("a\r\nb", 3), ("🎮 x", 3), ("각", 1),
])
def test_graphemes(text, count):
    assert graphemes(text) == count


def test_links_are_shortened_like_in_the_app():
    assert rich("Los: https://example.com/a/very/long/path?with=query.")[0] == "Los: example.com/a/very/long/...."
    assert rich("(twitch.tv/me), www.example.de!")[1] == [(1, 13, "https://twitch.tv/me"), (16, 30, "https://www.example.de")]
    assert rich("Hallo.Es geht um 9.30 los, me@example.com")[1] == []
    assert text_length("x" * 280 + " https://example.com/" + "y" * 200) == 281 + 11 + 16
    assert text_length("one\n---\nthree") == 5


async def test_text_with_everything(sky, make_job):
    text = "Grüße 🎮 @friend.bsky.social @nobody.example.com #Gärten, #1 https://example.com/live"
    job = make_job("bluesky", "post", text, secrets=SECRETS, options={"language": "de"})
    result = await publish(job)
    key, record = next(iter(sky.posts.items()))
    assert result.url == f"https://bsky.app/profile/me.bsky.social/post/{key}"
    assert features(record) == [("@friend.bsky.social", "did:plc:friend"), ("#Gärten", "Gärten"), ("example.com/live", "https://example.com/live")]
    assert record["langs"] == ["de"] and "nobody.example.com was not found" in result.warnings[0]
    card = record["embed"]["external"]
    assert (card["title"], card["description"], card["uri"]) == ("Grüner & blauer Stream", "Jeden Abend", "https://example.com/live")
    assert card["thumb"]["ref"]["$link"] in sky.blobs
    assert job.state["committed"] == 1


async def test_separate_link_becomes_the_card(sky, make_job):
    await publish(make_job("bluesky", "post", "Hallo", link="example.com/huge", secrets=SECRETS))
    record = next(iter(sky.posts.values()))
    assert record["text"] == "Hallo" and record["embed"]["external"]["uri"] == "https://example.com/huge" and "facets" not in record


@pytest.mark.parametrize("link", [
    "http://nas.example.com/", "http://meta.example.com/latest", "http://v6.example.com/", "http://loop.example.com:8080/",
    "https://hop.example.com/to/nas.example.com", "https://hop.example.com/to/meta.example.com", "https://hop.example.com/loop",
    "https://example.com/missing", "https://unknown.example.com/", "http://[::1]/", "https://[broken",
])
async def test_the_preview_never_reaches_the_home_network(sky, make_job, link):
    result = await publish(make_job("bluesky", "post", "Hallo", link=link, secrets=SECRETS))
    assert "no preview" in result.warnings[0]
    assert "thumb" not in next(iter(sky.posts.values()))["embed"]["external"]
    assert not any(call.split()[0] in ("nas.example.com", "meta.example.com", "v6.example.com") or call.startswith("loop.") for call in sky.calls)


@pytest.mark.parametrize("number, public", [
    ("8.8.8.8", True), ("10.1.2.3", False), ("172.17.0.1", False), ("100.64.0.1", False), ("0.0.0.0", False), ("224.0.0.1", False),
    ("::1", False), ("fe80::1%eth0", False), ("fd00::1", False), ("::ffff:8.8.8.8", False), ("64:ff9b::a00:1", False), ("2002:a00:1::", False),
    ("2606:4700:4700::1111", True),
])
def test_public_addresses(number, public):
    assert bluesky._is_public(number) is public


async def test_a_picture_that_is_none_is_left_out(sky, make_job):
    sky.picture = b"#EXTM3U\nfile:///etc/passwd"
    await publish(make_job("bluesky", "post", "https://example.com/", secrets=SECRETS))
    assert "thumb" not in next(iter(sky.posts.values()))["embed"]["external"] and not sky.blobs


async def test_big_preview_picture_is_made_smaller(sky, make_job):
    sky.picture += b"\0" * 1_100_000
    await publish(make_job("bluesky", "post", "https://example.com/", secrets=SECRETS))
    assert next(iter(sky.blobs.values()))[1] < 1_000_000


async def test_broken_page(sky, make_job):
    assert (await publish(make_job("bluesky", "post", "https://example.com/broken", secrets=SECRETS))).url


async def test_images(sky, make_job, samples):
    job = make_job("bluesky", "post", "Hallo", [File(samples / "wide.jpg", "image", "Ein Testbild"), samples / "square.png"], secrets=SECRETS, link="https://example.com/live")
    await publish(job)
    record = next(iter(sky.posts.values()))
    assert record["embed"]["$type"] == "app.bsky.embed.images" and record["embed"]["images"][0]["alt"] == "Ein Testbild"
    assert record["embed"]["images"][0]["aspectRatio"] == {"width": 1280, "height": 720}
    assert [mime for mime, _ in sky.blobs.values()] == ["image/jpeg", "image/png"]
    assert record["text"] == "Hallo\nexample.com/live" and features(record) == [("example.com/live", "https://example.com/live")]


async def test_gallery(sky, make_job, samples):
    await publish(make_job("bluesky", "post", "", [samples / "tall.jpg"] * 7, secrets=SECRETS))
    embed = next(iter(sky.posts.values()))["embed"]
    assert embed["$type"] == "app.bsky.embed.gallery" and len(embed["items"]) == 7


async def test_video(sky, make_job, samples):
    job = make_job("bluesky", "post", "Clip", [File(samples / "tall.mp4", "video", "Ein Clip")], secrets=SECRETS)
    await publish(job)
    embed = next(iter(sky.posts.values()))["embed"]
    assert bluesky.PLATFORM.type("post").alt_text == "all"
    assert embed["$type"] == "app.bsky.embed.video" and embed["alt"] == "Ein Clip" and embed["aspectRatio"] == {"width": 360, "height": 640}
    assert job.state["committed"] == 1


async def test_video_problems(sky, make_job, samples):
    def job(*files):
        return make_job("bluesky", "post", "Clip", files, secrets=SECRETS)

    with pytest.raises(Rejected, match="either images or one video"):
        await publish(job(samples / "tall.mp4", samples / "tall.mp4"))
    sky.job_states = ["JOB_STATE_ENCODING", "JOB_STATE_FAILED"]
    with pytest.raises(Rejected, match="Video is broken"):
        await publish(job(samples / "tall.mp4"))
    sky.can_upload = False
    with pytest.raises(DriverError, match="Daily limit"):
        await publish(job(samples / "tall.mp4"))
    assert not sky.posts


async def test_thread(sky, make_job, samples):
    job = make_job("bluesky", "post", "Eins\n---\nZwei\n---\nDrei", [samples / "wide.jpg"], secrets=SECRETS, link="https://example.com/live")
    result = await publish(job)
    keys, records = list(sky.posts), list(sky.posts.values())
    assert [record["text"] for record in records] == ["Eins", "Zwei", "Drei"]
    assert "reply" not in records[0] and records[2]["reply"]["root"]["uri"].endswith(keys[0]) and records[2]["reply"]["parent"]["cid"] == f"cid-{keys[1]}"
    assert records[0]["embed"]["$type"].endswith("images") and "embed" not in records[1] and records[2]["embed"]["$type"].endswith("external")
    assert records[0]["createdAt"] < records[1]["createdAt"] < records[2]["createdAt"]
    assert result.url.endswith(keys[0]) and job.state["committed"] == 1


async def test_thread_stops_in_the_middle(sky, make_job):
    sky.fail = [None, Bluesky.no(429, "RateLimitExceeded", "")]
    job = make_job("bluesky", "post", "Eins\n---\nZwei\n---\nDrei", secrets=SECRETS)
    result = await publish(job)
    assert len(sky.posts) == 1 and result.url and "first 1 of 3" in result.warnings[0] and job.state["committed"] == 1


async def test_too_long(sky, make_job, samples):
    with pytest.raises(Rejected, match="too long"):
        await publish(make_job("bluesky", "post", "x" * 301, secrets=SECRETS))
    with pytest.raises(Rejected, match="with the link"):
        await publish(make_job("bluesky", "post", "x" * 295, [samples / "wide.jpg"], link="https://example.com/live", secrets=SECRETS))
    assert not sky.posts


async def test_the_editor_knows_where_the_link_goes(sky, make_job, samples):
    """With pictures it is part of the text, otherwise it becomes a card below the last post and does not count."""
    link, short = "https://example.com/live", len("\nexample.com/live")
    measure = bluesky.PLATFORM.measure
    assert [measure("post", "x" * 295, link, options) for options in ({}, {"media": []}, {"media": [7]})] == [295, 295, 295 + short]
    assert measure("post", "Eins\n---\n" + "x" * 295, link, {"media": [7]}) == 295 and measure("post", f"Hallo {link}", link, {"media": [7]}) == 6 + 16
    account = {"id": 1, "platform": "bluesky", "label": "Me", "status": "connected", "options": {}}
    post = {"title": "", "text": "x" * 300, "link": link, "media": []}
    assert check_target(None, post, account, "post", {})["errors"] == []
    await publish(make_job("bluesky", "post", post["text"], link=link, secrets=SECRETS))
    await publish(make_job("bluesky", "post", "x" * (300 - short), [samples / "wide.jpg"], link=link, secrets=SECRETS))
    assert len(sky.posts) == 2


async def test_a_rehearsal_shows_the_warnings(sky, make_job):
    job = make_job("bluesky", "post", "Hallo @nobody.example.com", mode="rehearse", secrets=SECRETS)
    with pytest.raises(StopBeforeSending):
        await publish(job)
    assert "nobody.example.com was not found" in job.lines[0]


async def test_refused(sky, make_job):
    sky.fail = [Bluesky.no(400, "InvalidRequest", "Invalid app.bsky.feed.post record")]
    with pytest.raises(Rejected, match="Invalid app.bsky"):
        await publish(make_job("bluesky", "post", "Hallo", secrets=SECRETS))


@pytest.mark.parametrize("answer, error", [
    (Bluesky.no(429, "RateLimitExceeded", ""), DriverError), (Bluesky.no(401, "InvalidToken", ""), NeedsLogin),
    (Bluesky.no(400, "ExpiredToken", ""), DriverError), (httpx.ConnectError("refused"), DriverError),
])
async def test_certainly_not_sent(sky, make_job, answer, error):
    sky.fail = [answer]
    job = make_job("bluesky", "post", "Hallo", secrets=SECRETS)
    with pytest.raises(error) as caught:
        await publish(job)
    assert not isinstance(caught.value, Rejected) and job.state["committed"] == 0


@pytest.mark.parametrize("answer", [httpx.Response(502), httpx.ReadTimeout("slow")])
@pytest.mark.parametrize("stored", [True, False])
async def test_lost_answer(sky, make_job, answer, stored):
    """The server is asked whether the post exists. If it does not know it, the outcome stays open."""
    answer.stored = stored
    sky.fail = [answer]
    job = make_job("bluesky", "post", "Hallo", secrets=SECRETS)
    if stored:
        assert (await publish(job)).url.endswith(next(iter(sky.posts)))
    else:
        with pytest.raises(RuntimeError, match="did not confirm"):
            await publish(job)
    assert job.state["committed"] == 1


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(sky, make_job, samples, mode):
    job = make_job("bluesky", "post", "Hallo", [samples / "wide.jpg"], mode=mode, secrets=SECRETS)
    with pytest.raises(StopBeforeSending):
        await publish(job)
    assert not sky.posts and job.state["committed"] == 0


async def test_verify(sky, make_job):
    assert await verify(SECRETS, {}) == "@me.bsky.social"
    assert await verify({**SECRETS, "handle": "me"}, {}) == "@me.bsky.social"
    with pytest.raises(NeedsLogin, match="app password"):
        await verify({**SECRETS, "password": "wrong"}, {})
    with pytest.raises(NeedsLogin):
        await publish(make_job("bluesky", "post", "Hallo", secrets={**SECRETS, "password": "wrong"}))
    sky.active = False
    with pytest.raises(NeedsLogin, match="suspended"):
        await verify(SECRETS, {})
