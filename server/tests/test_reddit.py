import json
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import FakeBrowsers

from castwerk.compose import check_target
from castwerk.platforms.base import NeedsLogin, Rejected, StopBeforeSending
from castwerk.platforms.reddit import PLATFORM, community_name, publish

PAGES = {"https://www.reddit.com/r/": "reddit.html", "https://www.reddit.com/sent": "reddit.html"}


def sent(browsers):
    found = [r for r in browsers.requests if "/sent?" in r]
    return [json.loads(parse_qs(urlsplit(r.split(" ", 1)[1]).query)["body"][0]) for r in found]


@pytest.fixture
def post(make_job):
    """Publish and return (result, what the site received, job)."""

    async def run(kind, text="", files=(), title="Mein Titel", subreddit="gaming", link="", mode="auto", **options):
        browsers = FakeBrowsers(PAGES)
        job = make_job("reddit", kind, text, files, mode=mode, browsers=browsers, title=title, link=link, options={"subreddit": subreddit, **options})
        run.job, run.browsers = job, browsers
        result = await publish(job)
        assert job.state["committed"] == 1 and len(sent(browsers)) == 1
        return result, sent(browsers)[0], job

    return run


@pytest.mark.parametrize("value,name", [
    ("gaming", "gaming"), ("r/gaming", "gaming"), ("/r/gaming/", "gaming"), ("https://www.reddit.com/r/gaming/", "gaming"),
    ("u_me", "u_me"), ("u/me", "u_me"), ("reddit.com/user/me", "u_me"),
])
def test_community_name(value, name):
    assert community_name(value) == name


@pytest.mark.parametrize("value", ["", "two words", "https://example.com/r/gaming", "gaming/submit"])
def test_bad_community_name(value):
    with pytest.raises(Rejected):
        community_name(value)


def check(kind="text", text="Hallo", link="", **options):
    account = {"id": 1, "platform": "reddit", "label": "Me", "status": "connected", "options": {}}
    post = {"title": "", "text": text, "link": link, "media": []}
    return check_target(None, post, account, kind, {"subreddit": "gaming", "title": "Titel", **options})["errors"]


def test_the_editor_knows_community_names():
    assert check(subreddit="https://www.reddit.com/r/gaming/") == []
    assert "not the name of a Reddit community" in " ".join(check(subreddit="https://example.com/r/gaming"))
    assert check(subreddit="") == ["Community is missing"]


async def test_the_editor_counts_like_the_site(post):
    """The field of the title counts UTF-16 units. The link is part of the text, except in a link post, where it has its own field."""
    link = "https://example.com/a"
    assert check(title="🎮" * 150) == [] and "Title is too long" in check(title="🎮" * 151)[0]
    with pytest.raises(Rejected, match="limit 300"):
        await post("text", title="🎮" * 151)
    fits = "x" * (40_000 - 2 - len(link))
    assert check(text=fits, link=link) == [] and "1 characters too long" in check(text=fits + "x", link=link)[0]
    assert check("link", fits + "x", link) == []
    with pytest.raises(Rejected, match="too long"):
        await post("text", fits + "x", link=link)
    assert post.job.state["committed"] == 0


def test_reddit_takes_no_descriptions():
    assert [kind.alt_text for kind in PLATFORM.types] == ["", "", ""]


async def test_text(post):
    result, body, _ = await post("text", "Hallo r/gaming\n\nzweiter Absatz", link="https://example.com/a")
    assert result.url == "https://www.reddit.com/r/gaming/comments/abc123/" and not result.warnings
    assert body["type"] == "TEXT" and body["title"] == "Mein Titel"
    assert body["body"].split() == ["Hallo", "r/gaming", "zweiter", "Absatz", "https://example.com/a"]
    assert not body["nsfw"] and not body["spoiler"] and not body["flair"]


async def test_link(post):
    result, body, _ = await post("link", link="https://example.com/a")
    assert result.url == "https://www.reddit.com/r/gaming/comments/def456/"
    assert body["type"] == "LINK" and body["link"] == "https://example.com/a" and not body["body"].strip()


async def test_images_with_flair_and_marks(post, samples):
    result, body, _ = await post("media", "Dazu ein Text", [samples / "wide.jpg", samples / "tall.jpg"], subreddit="oldpage", flair="art", nsfw=True, spoiler=True)
    assert result.url == "https://www.reddit.com/r/oldpage/comments/ghi789/video/"
    assert body["type"] == "IMAGE" and body["files"] == ["wide.jpg", "tall.jpg"] and body["body"].strip() == "Dazu ein Text"
    assert (body["flair"], body["nsfw"], body["spoiler"]) == ("Art", True, True)


async def test_video(post, samples):
    result, body, _ = await post("media", files=[samples / "tall.mp4"], title='Ein "Clip"')
    assert body["files"] == ["tall.mp4"] and result.url.endswith("/ghi789/video/")


async def test_missing_extras_are_only_warnings(post):
    result, body, _ = await post("link", "Text ohne Feld", link="https://example.com/a", subreddit="nobody")
    assert body["body"] == "" and "missing" in result.warnings[0]
    result, body, _ = await post("text", "Hallo", subreddit="noflair", flair="Art")
    assert "no flair" in result.warnings[0]
    with pytest.raises(StopBeforeSending):
        await post("text", "Hallo", subreddit="noflair", flair="Art", mode="assist")
    assert any("no flair" in line for line in post.job.lines)


async def test_unknown_flair_lists_the_known_ones(post):
    with pytest.raises(Rejected, match="No flair, Show off, Martial Arts, Art"):
        await post("text", "Hallo", flair="Kunst")
    assert post.job.state["committed"] == 0


async def test_refusals_before_sending(post, samples):
    with pytest.raises(Rejected, match="does not allow"):
        await post("media", files=[samples / "wide.jpg"], subreddit="textonly")
    with pytest.raises(Rejected, match="Unsupported file"):
        await post("media", files=[samples / "square.png"])
    with pytest.raises(Rejected, match="one video"):
        await post("media", files=[samples / "wide.mp4", samples / "wide.jpg"])
    with pytest.raises(Rejected, match="title"):
        await post("text", "Hallo", title="")
    with pytest.raises(Rejected, match="needs a link"):
        await post("link", "Hallo")
    assert post.job.state["committed"] == 0


async def test_reddit_says_no(post):
    with pytest.raises(Rejected, match="too much"):
        await post("text", "Hallo", title="FAST")
    assert post.job.state["committed"] == 1


async def test_unclear_answer_stays_uncertain(post, monkeypatch):
    monkeypatch.setattr("castwerk.platforms.reddit.WAIT", 4)
    with pytest.raises(RuntimeError, match="Something went wrong"):
        await post("text", "Hallo", title="BROKEN")
    assert post.job.state["committed"] == 1


async def test_refused_by_automod(post):
    with pytest.raises(Rejected, match="AutoModerator"):
        await post("text", "Hallo", title="AUTOMOD", subreddit="strict")


async def test_a_vague_answer_next_to_the_rules_stays_uncertain(post, monkeypatch):
    """The rules were on the page before, so they are no answer. And “try again” does not say whether the post exists."""
    monkeypatch.setattr("castwerk.platforms.reddit.WAIT", 4)
    with pytest.raises(RuntimeError, match="Something went wrong"):
        await post("text", "Hallo", title="LATER", subreddit="strict")
    assert post.job.state["committed"] == 1


async def test_a_form_that_is_gone_confirms_nothing(post, monkeypatch):
    """The community shows a post with the same title, but it is a week old."""
    monkeypatch.setattr("castwerk.platforms.reddit.WAIT", 4)
    with pytest.raises(RuntimeError, match="new post is nowhere"):
        await post("text", "Hallo", title="VANISH")
    assert post.job.state["committed"] == 1


async def test_the_own_title_is_no_answer(post):
    result, *_ = await post("text", "Hallo", title="QUOTE: Why is spam not allowed?")
    assert result.url.endswith("/abc123/")


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(post, samples, mode):
    with pytest.raises(StopBeforeSending) as stop:
        await post("media", "Hallo", [samples / "wide.jpg"], mode=mode, nsfw=True)
    assert stop.value.shot and not sent(post.browsers) and post.job.state["committed"] == 0
    assert bool(post.browsers.left_open) == (mode == "assist")


async def test_signed_out(make_job):
    pages = {"https://www.reddit.com/r/": "302:https://www.reddit.com/login/?dest=x", "https://www.reddit.com/login": "reddit.html"}
    with pytest.raises(NeedsLogin):
        await publish(make_job("reddit", "text", "Hallo", title="T", options={"subreddit": "gaming"}, browsers=FakeBrowsers(pages)))
