"""The check in the editor, against the real platforms: nobody should learn about a missing field at 3 a.m."""

import pytest

from castwerk.compose import check_target
from castwerk.db import Database
from castwerk.platforms import DRIVERS, MODULES
from castwerk.platforms.base import StopBeforeSending, left_out

EMPTY = {"title": "", "text": "Hi", "link": "", "media": []}


@pytest.fixture
def db_check(config):
    db = Database(config.db_path)
    ids = {}
    for name, kind, duration in (("photo", "image", 0), ("film", "video", 10), ("film2", "video", 10)):
        ids[name] = db.insert(
            "media", name=name, file=name, kind=kind, mime="", sha256=name, size=1, width=1080, height=1350, duration=duration, created_at="2026-12-22T12:00:00Z",
        )

    def run(platform: str, post_type: str, options=None, account=None, files=(), **post) -> dict:
        account = {"id": 1, "platform": platform, "label": "Me", "status": "connected", "options": account or {}}
        return check_target(db, {**EMPTY, "media": [ids[name] for name in files], **post}, account, post_type, options or {})

    yield run
    db.close()


@pytest.fixture
def check(db_check):
    return lambda *args, **more: db_check(*args, **more)["errors"]


def test_every_module_is_a_platform_of_its_own():
    assert tuple(DRIVERS) == MODULES and len(set(MODULES)) == 16


@pytest.mark.parametrize("platform", ["facebook", "bluesky", "mastodon", "linkedin"])
def test_only_one_video(check, platform):
    assert check(platform, "post", files=["film"]) == []
    assert "at most 1 video" in " ".join(check(platform, "post", files=["film", "film2"]))


def test_a_link_post_needs_a_link(check):
    options = {"subreddit": "twitch", "title": "Hi"}
    assert check("reddit", "link", options) == ["needs a link"]
    assert check("reddit", "link", options, link="https://example.com") == []
    assert check("reddit", "link", {**options, "link": "https://example.com"}) == []


@pytest.mark.parametrize(("post", "options", "errors"), [
    ({"text": ""}, {}, ["needs a title or a text"]), ({"text": "Hi"}, {}, []), ({"text": "", "title": "Hi"}, {}, []), ({"text": ""}, {"title": "Hi"}, []),
])
def test_a_video_needs_some_name(check, post, options, errors):
    assert check("youtube", "video", options, files=["film"], **post) == errors


def test_the_title_of_a_text_post_is_enough(check):
    assert check("reddit", "text", {"subreddit": "twitch", "title": "Hi"}, text="") == []
    assert check("reddit", "text", {"subreddit": "twitch"}, text="") == ["Title is missing"]


@pytest.mark.parametrize(("value", "errors"), [("false", 1), ("yes", 1), (3, 1), (True, 0), (False, 0), ("", 0)])
def test_a_switch_takes_no_text(check, value, errors):
    """A script that sends "false" as a text would leave the comments open."""
    assert len(check("tiktok", "video", {"comments": value}, files=["film"])) == errors


def test_the_link_counts_where_it_is_part_of_the_text(check):
    """On Bluesky a link becomes a card, but next to pictures it has to go into the text."""
    long, link = "x" * 290, "https://example.com/abcdef"
    assert check("bluesky", "post", text=long, link=link) == []
    assert "too long" in check("bluesky", "post", text=long, link=link, files=["photo"])[0]


@pytest.mark.parametrize(("text", "missing"), [
    ("Clip: https://twitch.tv/me/clip/Funny", True), ("See https://twitch.tv/me?x=1", True), ("https://twitch.tv/me.de", True), ("https://twitch.tv/me2", True),
    ("Hi", True),
    ("Live: https://twitch.tv/me", False), ("Live (https://twitch.tv/me), now", False), ("https://twitch.tv/me/\nNow", False), ("https://twitch.tv/me. Now", False),
    ("_https://twitch.tv/me_", False), ("Kennst du https://twitch.tv/me?", False), ("今 https://twitch.tv/meで配信中", False),
])
def test_a_longer_address_is_another_link(text, missing):
    """The link of the channel was left out of the post when the text had the address of a clip."""
    assert left_out(text, "https://twitch.tv/me") == ("https://twitch.tv/me" if missing else "")
    assert left_out(text, "https://twitch.tv/me/") == ("https://twitch.tv/me/" if missing else "")
    assert not left_out(text, "")


@pytest.mark.parametrize(
    ("platform", "post_type", "limit"),
    [("pinterest", "pin", 500), ("kofi", "article", 500), ("x", "post", 1000), ("discord", "message", 1024), ("mastodon", "post", 1500)],
)
def test_a_long_description_is_announced(db_check, platform, post_type, limit):
    def notes(count: int) -> list[str]:
        return [note for note in db_check(platform, post_type, {"title": "Hi", "alt": {"1": "x" * count}}, {"handle": "me"}, ["photo"])["notes"] if "cut" in note]

    assert not notes(limit) and f"after {limit} characters" in notes(limit + 1)[0]


def test_a_description_that_is_not_cut(db_check):
    long = {"alt": {"1": "x" * 5000, "2": "x" * 5000}}
    assert not any("cut" in note for note in db_check("bluesky", "post", long, {"handle": "me"}, ["photo"])["notes"])
    notes = " ".join(db_check("x", "post", long, {}, ["film"])["notes"])
    assert "no video descriptions" in notes and "cut" not in notes


def test_a_missing_setting_of_the_account(check):
    assert check("kofi", "update") == ["Ko-fi name is missing in the settings of the account"]
    assert check("kofi", "update", account={"handle": "me"}) == []


@pytest.mark.parametrize(("platform", "own", "length", "errors"), [("x", "", 281, 1), ("x", "25000", 281, 0), ("mastodon", "", 501, 1), ("mastodon", "5000", 501, 0)])
def test_a_longer_text_when_the_account_may(check, platform, own, length, errors):
    assert len(check(platform, "post", account={"max_text": own}, text="x" * length)) == errors


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
def test_warnings_are_shown_before_a_rehearsal_ends(make_job, mode):
    job = make_job("x", "post", mode=mode)
    with pytest.raises(StopBeforeSending):
        job.commit(["The topic could not be set."])
    assert job.lines == ["warning: The topic could not be set."] and not job.state["committed"]


@pytest.mark.parametrize(("answers", "words"), [
    (["Yes", "No"], ""), ("Yes\nNo\n\n", ""), (["Yes", " "], "at least 2 answers"), (None, "at least 2 answers"), (["Yes", "yes"], "are the same"),
    (list("abcde"), "at most 4 answers"), (["Yes", "x" * 52], "2 characters too long (limit 50)"),
])
def test_the_answers_of_a_poll(check, answers, words):
    errors = check("mastodon", "poll", {"answers": answers} if answers else {}, text="Friday?")
    assert words in errors[0] if words else not errors


def test_an_answer_is_counted_like_the_field_for_it(check):
    """In the text of a post, X and Mastodon count every link as 23 characters."""
    link = "https://example.com/" + "x" * 40
    assert "10 characters too long" in check("mastodon", "poll", {"answers": ["a", link]}, text="Which one?")[0]


def test_a_poll_with_a_question_of_its_own_is_not_empty(check):
    assert check("linkedin", "poll", {"answers": ["a", "b"], "question": "Which one?"}, text="") == []
    assert "needs a question" in " ".join(check("linkedin", "poll", {"answers": ["a", "b"]}, text=""))
    assert "the post is empty" in check("linkedin", "poll", {}, text="")


def test_a_poll_takes_no_files(check):
    assert "takes no media" in check("discord", "poll", {"answers": ["a", "b"]}, files=["photo"], text="Friday?")
