import json
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import FakeBrowsers

from castwerk.compose import check_target
from castwerk.platforms.base import DriverError, File, NeedsLogin, Rejected, StopBeforeSending
from castwerk.platforms.pinterest import PLATFORM, publish

TOOL = "https://www.pinterest.com/pin-creation-tool/"
PAGES = {TOOL: "pinterest.html", "https://www.pinterest.com/sent": "pinterest.html", "https://www.pinterest.com/pin/": "pinterest.html"}


def sent(browsers):
    found = [r for r in browsers.requests if "/sent?" in r]
    return [json.loads(parse_qs(urlsplit(r.split(" ", 1)[1]).query)["body"][0]) for r in found]


@pytest.fixture
def post(make_job):
    async def run(file, text="", mode="auto", title="", link="", board="Kunst", cookie="", pages=PAGES):
        jar = [{"name": cookie.split("=")[0], "value": cookie.split("=")[1], "domain": "www.pinterest.com", "path": "/"}] if cookie else []
        browsers = FakeBrowsers(pages, jar)
        job = make_job("pinterest", "pin", text, [file], mode=mode, browsers=browsers, title=title, link=link, options={"board": board})
        run.job, run.browsers = job, browsers
        result = await publish(job)
        assert job.state["committed"] == 1 and len(sent(browsers)) == 1
        return result, sent(browsers)[0]

    return run


@pytest.mark.parametrize("cookie", ["", "lang=de"])
async def test_image(post, samples, cookie):
    image = File(samples / "tall.jpg", "image", "Ein Testbild")
    result, body = await post(image, "Beschreibung #kunst\nzweite Zeile", title="Mein Pin", link="https://example.com/a", cookie=cookie)
    assert result.url == "https://www.pinterest.com/pin/123456/" and not result.warnings
    assert body["text"].split() == ["Beschreibung", "#kunst", "zweite", "Zeile"]
    del body["text"]
    assert body == {"file": "tall.jpg", "title": "Mein Pin", "link": "https://example.com/a", "board": "Kunst", "alt": "Ein Testbild"}


def check(text="Hallo", link="", title=""):
    account = {"id": 1, "platform": "pinterest", "label": "Me", "status": "connected", "options": {}}
    post = {"title": "", "text": text, "link": link, "media": []}
    return [error for error in check_target(None, post, account, "pin", {"board": "Kunst", "title": title})["errors"] if "needs at least" not in error]


async def test_the_editor_counts_what_is_typed(post, samples):
    """The link has its own field. A space follows a hashtag at the end of a line, or Enter would pick a suggestion."""
    fits = "🎮" + "x" * 792 + " #kunst"[:5]
    assert check(fits, "https://example.com") == [] and "1 characters too long" in check(fits + "x")[0]
    assert check(title="🎮" * 50) == [] and "Title is too long" in check(title="🎮" * 51)[0]
    result, body = await post(samples / "wide.jpg", fits)
    assert len(body["text"].strip()) == 798 and not result.warnings
    with pytest.raises(Rejected, match="limit 800"):
        await post(samples / "wide.jpg", fits + "x")


async def test_video_with_little_else(post, samples):
    result, body = await post(File(samples / "tall.mp4", "video", "Ein Clip"), title="NOLINK", board='Rezepte "süß"')
    assert result.url == "" and not result.warnings
    assert body["file"] == "tall.mp4" and body["board"] == 'Rezepte "süß"' and body["text"] == ""
    assert body["alt"] == "Ein Clip" and PLATFORM.type("pin").alt_text == "all"


async def test_missing_description_field_is_only_a_warning(post, samples):
    result, body = await post(File(samples / "wide.jpg", "image", "Ein Testbild"), cookie="noalt=1")
    assert body["alt"] == "" and "description" in result.warnings[0]


async def test_unknown_board_lists_the_known_ones(post, samples):
    with pytest.raises(Rejected, match="Your boards: Kunst, Kunst und Musik, Rezepte"):
        await post(samples / "wide.jpg", board="Musik")
    assert post.job.state["committed"] == 0


async def test_refusals(post, samples):
    with pytest.raises(Rejected, match="may be spam"):
        await post(samples / "wide.jpg", title="SPAM")
    assert post.job.state["committed"] == 1
    with pytest.raises(Rejected, match="could not be uploaded"):
        await post(samples / "square.png")
    with pytest.raises(Rejected, match="Not a valid address"):
        await post(samples / "wide.jpg", link="https://spam.example")
    with pytest.raises(Rejected, match="needs a board"):
        await post(samples / "wide.jpg", board="")
    with pytest.raises(Rejected, match="limit 100"):
        await post(samples / "wide.jpg", title="x" * 101)
    assert post.job.state["committed"] == 0


async def test_no_answer_stays_uncertain(post, samples, monkeypatch):
    monkeypatch.setattr("castwerk.platforms.pinterest.WAIT", 3)
    with pytest.raises(RuntimeError, match="did not confirm"):
        await post(samples / "wide.jpg", title="SILENT")
    assert post.job.state["committed"] == 1


@pytest.mark.parametrize("title, text", [
    ("VAGUE", ""), ("GONE", ""), ("SILENT", "“Your Pin has been published!” is what I want to read"),
])
async def test_only_pinterest_itself_can_confirm_or_refuse(post, samples, monkeypatch, title, text):
    """No reason, no editor any more, and the words of a success that the user typed: nobody knows whether the Pin exists."""
    monkeypatch.setattr("castwerk.platforms.pinterest.WAIT", 3)
    with pytest.raises(RuntimeError, match="did not confirm"):
        await post(samples / "wide.jpg", text, title=title)
    assert post.job.state["committed"] == 1 and not sent(post.browsers)


async def test_the_own_title_is_no_answer(post, samples):
    result, _ = await post(samples / "wide.jpg", title="No limit, no spam")
    assert result.url.endswith("/pin/123456/")


async def test_the_address_of_the_pin_confirms_it(post, samples):
    result, _ = await post(samples / "wide.jpg", title="ADDRESS")
    assert result.url == "https://www.pinterest.com/pin/98765/"


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(post, samples, mode):
    with pytest.raises(StopBeforeSending) as stop:
        await post(samples / "wide.jpg", "Hallo", mode=mode)
    assert stop.value.shot and not sent(post.browsers) and post.job.state["committed"] == 0
    assert bool(post.browsers.left_open) == (mode == "assist")


async def test_signed_out(post, samples):
    with pytest.raises(NeedsLogin):
        await post(samples / "wide.jpg", pages={TOOL: "302:https://www.pinterest.com/login/?next=x", "https://www.pinterest.com/login": "pinterest.html"})


async def test_an_upload_that_fails_late(post, samples, tmp_path):
    video = tmp_path / "late.mp4"
    video.write_bytes((samples / "tall.mp4").read_bytes())
    with pytest.raises(DriverError, match="Please try again") as caught:
        await post(video, "Hallo")
    assert caught.value.retry and not sent(post.browsers) and not post.job.state["committed"]
