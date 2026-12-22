import json
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import FakeBrowsers

from castwerk.platforms import snapchat
from castwerk.platforms.base import DriverError, NeedsHuman, NeedsLogin, PageChanged, Rejected, StopBeforeSending
from castwerk.platforms.snapchat import PLATFORM, publish

PAGES = {"https://profile.snapchat.com/": "snapchat.html"}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(snapchat, "WAIT", 3)


def sent(browsers):
    found = [r for r in browsers.requests if "/sent?" in r]
    return [json.loads(parse_qs(urlsplit(r.split(" ", 1)[1]).query)["body"][0]) for r in found]


def pressed(browsers):
    return any("/pressed" in r for r in browsers.requests)


@pytest.mark.parametrize("post_type", ["story", "spotlight"])
async def test_auto(make_job, samples, post_type):
    browsers = FakeBrowsers(PAGES)
    job = make_job("snapchat", post_type, "Neuer Clip", [samples / "tall.mp4"], browsers=browsers)
    result = await publish(job)
    assert result.url == "" and result.warnings == [] and job.state["committed"] == 1
    [body] = sent(browsers)
    assert (body["story"], body["spotlight"]) == (post_type == "story", post_type == "spotlight")
    assert body["text"] == ("Neuer Clip" if post_type == "spotlight" else "")  # the editor says that a story has no text


@pytest.mark.parametrize(("text", "count"), [
    ("QUIET", 1),  # the form is gone without a word
    ("DEAD, your snap was posted and successfully submitted", 0),  # the user's own words are no confirmation
    ("REFUSE", 0),
])
async def test_without_a_clear_answer_it_stays_open(make_job, samples, text, count):
    browsers = FakeBrowsers(PAGES)
    job = make_job("snapchat", "spotlight", text, [samples / "tall.mp4"], browsers=browsers)
    with pytest.raises(RuntimeError, match="did not confirm"):
        await publish(job)
    assert job.state["committed"] == 1 and len(sent(browsers)) == count


async def test_a_clear_no(make_job, samples):
    browsers = FakeBrowsers(PAGES)
    job = make_job("snapchat", "spotlight", "LIMIT", [samples / "tall.mp4"], browsers=browsers)
    with pytest.raises(Rejected, match="reached the limit"):
        await publish(job)
    assert job.state["committed"] == 1 and not sent(browsers)


async def test_words_of_the_user_are_no_message(make_job, samples):
    browsers = FakeBrowsers(PAGES)
    text = "Upload failed? Something went wrong yesterday"
    await publish(make_job("snapchat", "spotlight", text, [samples / "tall.mp4"], browsers=browsers))
    assert sent(browsers)[0]["text"] == text


@pytest.mark.parametrize(("text", "count"), [("Hallo", 1), ("Hallo https://example.com", 0)])
async def test_a_lost_link_is_mentioned(make_job, samples, text, count):
    result = await publish(make_job("snapchat", "spotlight", text, [samples / "tall.mp4"], link="https://example.com", browsers=FakeBrowsers(PAGES)))
    assert len(result.warnings) == count


@pytest.mark.parametrize(("name", "kind", "text"), [
    ("broken.mp4", DriverError, "did not take the file"), ("late.mp4", DriverError, "did not take the file"), ("newuser.mp4", NeedsHuman, "Creator Terms"),
])
async def test_stops_before_sending(make_job, samples, tmp_path, name, kind, text):
    file = tmp_path / name
    file.write_bytes((samples / "tall.mp4").read_bytes())
    browsers = FakeBrowsers(PAGES)
    job = make_job("snapchat", "story", files=[file], browsers=browsers)
    with pytest.raises(kind, match=text):
        await publish(job)
    assert job.state["committed"] == 0 and not sent(browsers)


@pytest.mark.parametrize("mode", ["assist", "auto"])
async def test_unknown_page_layout(make_job, samples, config, mode):
    """The names are guesses: assist mode still hands the uploaded file over, automatic mode must not post anywhere."""
    config.data_dir.mkdir(exist_ok=True)
    unknown = dict.fromkeys(("story", "spotlight", "description", "send"), "#unknown")
    (config.data_dir / "selectors.json").write_text(json.dumps({"snapchat": unknown}))
    browsers = FakeBrowsers(PAGES)
    job = make_job("snapchat", "spotlight", "Hallo", [samples / "tall.mp4"], mode=mode, browsers=browsers)
    with pytest.raises(StopBeforeSending if mode == "assist" else PageChanged):
        await publish(job)
    assert not sent(browsers) and job.state["committed"] == 0
    if mode == "assist":
        assert browsers.left_open and any("Send to" in line for line in job.lines) and any("description" in line for line in job.lines)


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(make_job, samples, mode):
    browsers = FakeBrowsers(PAGES)
    job = make_job("snapchat", "story", files=[samples / "tall.mp4"], mode=mode, browsers=browsers)
    with pytest.raises(StopBeforeSending) as stop:
        await publish(job)
    assert stop.value.shot and not pressed(browsers) and job.state["committed"] == 0
    assert bool(browsers.left_open) == (mode == "assist")


async def test_signed_out(make_job, samples):
    pages = {"https://profile.snapchat.com/": "302:https://accounts.snapchat.com/accounts/v2/login", "https://accounts.snapchat.com/": "snapchat.html"}
    with pytest.raises(NeedsLogin):
        await publish(make_job("snapchat", "story", files=[samples / "tall.mp4"], browsers=FakeBrowsers(pages)))


def test_starts_in_assist_mode():
    assert all(kind["default_mode"] == "assist" and kind["alt_text"] == "" for kind in PLATFORM.public()["types"])


def test_length():
    assert PLATFORM.text_length("🎮") == 2  # the field counts like JavaScript
