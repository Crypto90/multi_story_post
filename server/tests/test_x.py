import pytest
from meta_site import Site

from castwerk.compose import check_target
from castwerk.db import Database
from castwerk.platforms import x
from castwerk.platforms.base import DriverError, File, NeedsLogin, Rejected, StopBeforeSending
from castwerk.platforms.x import PLATFORM, longest_part, publish, weighted_length

PAGES = {"https://x.com/compose/post": "x.html"}
API = "/i/api/graphql/"


def created(number: int = 42) -> tuple[int, dict]:
    user = {"result": {"core": {"screen_name": "me"}}}
    return 200, {"data": {"create_tweet": {"tweet_results": {"result": {"rest_id": str(number), "core": {"user_results": user}}}}}}


def refused(message: str, code: int) -> tuple[int, dict]:
    return 200, {"errors": [{"message": message, "code": code}], "data": {"create_tweet": {}}}


DUPLICATE = refused("Authorization: Status is a duplicate. (187)", 187)


def site(*answers):
    return Site(PAGES, {API: answers or [created()]})


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(x, "WAIT", 4)
    monkeypatch.setattr(x, "PREVIEW_SECONDS", 3)


def test_length():
    assert weighted_length("Hallo Welt") == 10
    assert weighted_length("see https://example.com/a/very/long/path?with=query") == 4 + 23
    for sign in ("🎉", "🇩🇪", "👨‍👩‍👧‍👦", "❤️‍🔥", "1️⃣", "👍🏽", "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f", "日"):
        assert weighted_length(sign) == 2, sign
    for link in ("example.de", "orf.at", "meineseite.ch", "a.info", "example.com.au", "sub.example.co.uk/x?y=1", "twitch.tv/me"):
        assert weighted_length(link) == 23 and weighted_length(f"({link}).") == 26, link
    assert weighted_length("mail me@example.com") == 19 and weighted_length("Node.js 10.5") == 12
    assert longest_part("one\n---\nthree") == 5


def test_the_editor_counts_the_link(config):
    assert PLATFORM.measure("post", "x" * 270, "https://example.com/a/long/path", {}) == 270 + 1 + 23
    assert PLATFORM.measure("post", "x" * 280 + "\n---\nend", "https://example.com", {}) == 280  # the link goes to the last part
    assert PLATFORM.measure("post", "see https://example.com", "https://example.com", {}) == 4 + 23
    db = Database(config.db_path)
    account = {"id": 1, "platform": "x", "label": "Me", "status": "connected", "options": {}}
    post = {"title": "", "text": "x" * 270, "link": "https://example.com", "media": []}
    assert "together with what is added to it, such as the link, is 14 characters too long" in check_target(db, post, account, "post", {})["errors"][0]
    db.close()


async def test_too_long_with_the_link(make_job):
    browsers = site()
    with pytest.raises(Rejected, match="too long for X"):
        await publish(make_job("x", "post", "x" * 270, link="https://example.com", browsers=browsers))
    assert not browsers.requests


async def test_thread_with_image(make_job, samples):
    browsers = site(created(42), created(43))
    job = make_job("x", "post", "Heute live! 🎮\nZweite Zeile\n---\nTeil zwei", [samples / "wide.jpg"], browsers=browsers)
    result = await publish(job)
    assert result.url == "https://x.com/me/status/42" and not result.warnings
    assert job.state["committed"] == 1
    first, second = browsers.sent(API)
    assert first["media"] == 1 and first["text"].split("\n")[0] == "Heute live! 🎮" and second["text"].strip() == "Teil zwei"


async def test_description(make_job, samples):
    browsers = site()
    await publish(make_job("x", "post", "Hallo", [File(samples / "wide.jpg", "image", "Ein Testbild")], browsers=browsers))
    assert browsers.sent(API)[0]["alt"] == "Ein Testbild"


@pytest.mark.parametrize(("text", "url", "warnings"), [("TOAST", "https://x.com/me/status/42", 0), ("NOLINK", "", 1)])
async def test_the_message_confirms_too(make_job, text, url, warnings):
    """In case X renames its request."""
    result = await publish(make_job("x", "post", text, browsers=site((200, "not JSON"))))
    assert result.url == url and len(result.warnings) == warnings


@pytest.mark.parametrize("answer", [DUPLICATE, refused("This request looks like it might be automated.", 226)])
async def test_a_clear_no(make_job, quick, answer):
    """X answers 200 to a refusal as well."""
    job = make_job("x", "post", "Hallo", browsers=site(answer))
    with pytest.raises(Rejected, match="duplicate|already said|automated"):
        await publish(job)
    assert job.state["committed"] == 1


@pytest.mark.parametrize("answer", [refused("Timeout: Unspecified", 29), (500, "{}")])
async def test_a_general_error_leaves_it_open(make_job, quick, answer):
    browsers = site(answer)
    job = make_job("x", "post", "Hallo", browsers=browsers)
    with pytest.raises(RuntimeError, match="did not confirm"):
        await publish(job)
    assert job.state["committed"] == 1 and len(browsers.sent(API)) == 1


async def test_a_closed_editor_is_no_confirmation(make_job, quick):
    job = make_job("x", "post", "QUIET", browsers=site((500, "{}")))
    with pytest.raises(RuntimeError, match="did not confirm"):
        await publish(job)
    assert job.state["committed"] == 1


async def test_half_a_thread_is_not_refused(make_job, quick):
    browsers = site(created(42), DUPLICATE)
    with pytest.raises(RuntimeError, match="1 of 3 parts"):
        await publish(make_job("x", "post", "Eins\n---\nZwei\n---\nDrei", browsers=browsers))
    assert len(browsers.sent(API)) == 2


@pytest.mark.parametrize(("names", "kind"), [(["late.mp4"], DriverError), (["long.mp4"], Rejected), (["lost.jpg", "other.jpg"], DriverError)])
async def test_never_without_its_files(make_job, samples, tmp_path, quick, names, kind):
    """The upload may fail long after the preview is there."""
    files = [tmp_path / name for name in names]
    for file in files:
        file.write_bytes((samples / f"wide{file.suffix}").read_bytes())
    browsers = site()
    job = make_job("x", "post", "Mit Video", files, browsers=browsers)
    with pytest.raises(DriverError) as error:
        await publish(job)
    assert type(error.value) is kind and job.state["committed"] == 0 and not browsers.sent(API)


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(make_job, mode):
    browsers = site()
    job = make_job("x", "post", "Hallo", mode=mode, browsers=browsers)
    with pytest.raises(StopBeforeSending) as stop:
        await publish(job)
    assert stop.value.shot and not browsers.sent(API) and job.state["committed"] == 0
    assert bool(browsers.left_open) == (mode == "assist")


async def test_signed_out(make_job):
    pages = {"https://x.com/compose/post": "302:https://x.com/i/flow/login", "https://x.com/i/flow/login": "x.html"}
    with pytest.raises(NeedsLogin):
        await publish(make_job("x", "post", "Hallo", browsers=Site(pages)))


@pytest.mark.parametrize("text", ["Heute live! #gaming", "Danke @max", "Teil 1 #हिन्दी\n---\nTeil 2"])
async def test_the_list_of_suggestions_never_covers_the_button(make_job, text):
    browsers = site(created(1), created(2))
    assert (await publish(make_job("x", "post", text, browsers=browsers))).url.endswith("/1")
    assert [body["text"].strip() for body in browsers.sent(API)] == text.split("\n---\n")
