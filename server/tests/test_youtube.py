import re
from contextlib import asynccontextmanager

import pytest
from meta_site import Site, check

from castwerk.compose import check_target
from castwerk.db import Database
from castwerk.platforms import youtube
from castwerk.platforms.base import DriverError, NeedsHuman, NeedsLogin, PageChanged, Rejected, StopBeforeSending
from castwerk.platforms.youtube import PLATFORM, publish, title_of

CHANNEL = "UCtest0000000000000000"
STUDIO = f"https://studio.youtube.com/channel/{CHANNEL}/videos"
PAGES = {
    "https://www.youtube.com/upload": f"302:{STUDIO}/upload?d=ud",
    "https://studio.youtube.com/": "youtube_studio.html",
    "https://www.youtube.com/my_community": "youtube_posts.html",
    "https://www.youtube.com/channel/": "youtube_posts.html",
    "https://www.youtube.com/pressed": "youtube_posts.html",
}
SIGNED_OUT = {
    "https://www.youtube.com/": "302:https://accounts.google.com/v3/signin/identifier?continue=x",
    "https://accounts.google.com/": "youtube_posts.html",
}
SAVE, CREATE = "/youtubei/v1/video_manager/metadata_update", "/youtubei/v1/backstage/create_post"


class Tube(Site):
    """By default the server says nothing useful, so that the tests show what the page alone is good for."""

    def __init__(self, pages=PAGES, answer=(200, "{}")) -> None:
        super().__init__(pages, {"/youtubei/": [answer]})

    @asynccontextmanager
    async def attached(self, account_id: int, keep_open: bool = False):
        async with super().attached(account_id, keep_open) as context:
            await context.route(re.compile("/youtubei/"), self._answer)
            yield context


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(youtube, "WAIT", 8)
    monkeypatch.setattr(youtube, "LOOK", 4)
    monkeypatch.setattr(youtube, "EDITOR_SECONDS", 3)


def sent(browsers):
    return [body for body in browsers.sent(SAVE) if body.get("draftState")] + browsers.sent(CREATE)


def pressed(browsers):
    return any("/pressed" in r for r in browsers.requests)


def test_title(make_job):
    assert title_of(make_job("youtube", "video", "\n <b>Erste</b> Zeile \nZweite")) == "bErste/b Zeile"
    assert title_of(make_job("youtube", "video", "Text", title="Mein Titel")) == "Mein Titel"
    assert title_of(make_job("youtube", "video", "wort " * 40)) == ("wort " * 20).strip()
    assert title_of(make_job("youtube", "video", "x" * 140)) == "x" * 100
    assert title_of(make_job("youtube", "video", "🎮" * 60)) == "🎮" * 50  # the field counts like JavaScript


def test_the_editor_knows_it_before(config):
    link = "https://example.com"
    assert PLATFORM.measure("community", "🎮", link, {}) == 2 + 1 + len(link)
    assert PLATFORM.measure("video", "a <3 b", "", {}) == 5  # YouTube takes no < and >
    db = Database(config.db_path)
    account = {"id": 1, "platform": "youtube", "label": "Me", "status": "connected", "options": {"channel": "@me"}}

    def errors(post_type, options, **post):
        return " ".join(check_target(db, {"title": "", "text": "Hi", "link": "", "media": [], **post}, account, post_type, options)["errors"])

    assert "starts with UC" in errors("community", {})
    assert "such as the link, is 10 characters too long" in errors("community", {}, text="x" * 9990, link=link)
    assert "tags" not in errors("video", {"tags": ["let's play", "gaming"]})
    for tags in ("wort, " * 101, ["wort"] * 101):
        assert re.search(r"the tags are \d+ characters too long", errors("video", {"tags": tags}))
    db.close()


async def test_wide_video_with_everything(make_job, samples):
    browsers = Tube()
    options = {"visibility": "unlisted", "tags": "gaming, #let's play,, twitch", "playlist": "Let's Plays", "ai": True, "channel": CHANNEL}
    job = make_job(
        "youtube", "video", "Folge 1 <3\n\nMehr davon #gaming", [samples / "wide.mp4"], title="Let's Play #1", link="https://example.com",
        options=options, browsers=browsers,
    )
    result = await publish(job)
    assert result.url == "https://www.youtube.com/watch?v=AbCdEfGhIjK" and result.warnings == []
    assert job.state["committed"] == 1
    [body] = sent(browsers)
    assert body["arrived"] >= 100  # never published before the upload was complete
    assert body["title"] == "Let's Play #1"
    assert body["description"].split() == ["Folge", "1", "3", "Mehr", "davon", "#gaming", "https://example.com"]
    assert body["visibility"] == "UNLISTED" and body["kids"] is False and body["ai"] is True
    assert body["tags"] == "gaming, let's play, twitch" and body["playlists"] == ["Let's Plays"]


async def test_short_when_studio_opens_without_the_upload_window(make_job, samples, monkeypatch):
    monkeypatch.setattr(youtube, "WINDOW_SECONDS", 3)
    browsers = Tube({**PAGES, "https://www.youtube.com/upload": f"302:{STUDIO}"})
    job = make_job("youtube", "short", "Kurz #live", [samples / "tall.mp4"], options={"kids": True, "playlist": "Gibt es nicht"}, browsers=browsers)
    result = await publish(job)
    assert result.url == "https://www.youtube.com/shorts/AbCdEfGhIjK"
    assert len(result.warnings) == 1 and "Gibt es nicht" in result.warnings[0]
    [body] = sent(browsers)
    assert (body["title"], body["description"], body["visibility"], body["kids"], body["playlists"]) == ("Kurz #live", "Kurz #live", "PUBLIC", True, [])


async def test_tags_as_a_list(make_job, samples):
    """That is what scripts send. It used to fail after the video was in Studio."""
    browsers = Tube()
    await publish(make_job("youtube", "short", "Hallo", [samples / "tall.mp4"], options={"tags": ["gaming", "#let's play", 2026]}, browsers=browsers))
    assert sent(browsers)[0]["tags"] == "gaming, let's play, 2026"


async def test_too_many_tags(make_job, samples):
    browsers = Tube()
    with pytest.raises(Rejected, match="tags are"):
        await publish(make_job("youtube", "short", "Hallo", [samples / "tall.mp4"], options={"tags": ["wort"] * 101}, browsers=browsers))
    assert not browsers.requests


async def test_never_without_the_label(make_job, samples):
    browsers = Tube()
    job = make_job("youtube", "short", "STUCK", [samples / "tall.mp4"], options={"ai": True}, browsers=browsers)
    with pytest.raises(PageChanged, match="ai yes"):
        await publish(job)
    assert job.state["committed"] == 0 and not sent(browsers)


@pytest.mark.parametrize(("text", "message"), [("OOPS", "had a problem"), ("CLOSED", "did not confirm")])
async def test_without_a_clear_answer_it_stays_open(make_job, samples, text, message):
    """A closed window proves nothing, nor does the answer to a draft that was saved."""
    browsers = Tube(answer=(200, {"overallResult": {"resultCode": "UPDATE_SUCCESS"}}))
    job = make_job("youtube", "short", text, [samples / "tall.mp4"], browsers=browsers)
    with pytest.raises(RuntimeError, match=message):
        await publish(job)
    assert job.state["committed"] == 1 and not sent(browsers)


async def test_the_answer_confirms_too(make_job, samples):
    browsers = Tube(answer=(200, {"overallResult": {"resultCode": "UPDATE_SUCCESS"}}))
    result = await publish(make_job("youtube", "short", "SILENT", [samples / "tall.mp4"], options={"visibility": "private"}, browsers=browsers))
    assert result.url == "https://www.youtube.com/shorts/AbCdEfGhIjK" and sent(browsers)[0]["visibility"] == "PRIVATE"


async def test_blocked_after_the_button(make_job, samples):
    browsers = Tube()
    job = make_job("youtube", "short", "VERBOTEN", [samples / "tall.mp4"], browsers=browsers)
    with pytest.raises(Rejected, match="blocked the video"):
        await publish(job)
    assert job.state["committed"] == 1 and not sent(browsers)


@pytest.mark.parametrize(("name", "kind", "text"), [("limit.mp4", Rejected, "upload limit"), ("verify.mp4", NeedsHuman, "that it is you")])
async def test_studio_says_no(make_job, samples, tmp_path, name, kind, text):
    file = tmp_path / name
    file.write_bytes((samples / "tall.mp4").read_bytes())
    job = make_job("youtube", "short", "Hallo", [file], browsers=Tube())
    with pytest.raises(kind, match=text):
        await publish(job)
    assert job.state["committed"] == 0


async def test_wrong_channel(make_job, samples):
    browsers = Tube()
    job = make_job("youtube", "video", "Hallo", [samples / "wide.mp4"], options={"channel": "UCsomebodyelse"}, browsers=browsers)
    with pytest.raises(NeedsHuman, match="another YouTube channel"):
        await publish(job)
    assert job.state["committed"] == 0 and not sent(browsers)


async def test_channel_id_with_a_mistake(make_job, samples):
    browsers = Tube()
    with pytest.raises(Rejected, match="starts with UC"):
        await publish(make_job("youtube", "community", "Hallo", options={"channel": "@meinkanal"}, browsers=browsers))
    assert not browsers.requests


async def test_video_without_any_text(make_job, samples):
    browsers = Tube()
    with pytest.raises(Rejected, match="needs a title"):
        await publish(make_job("youtube", "video", "", [samples / "wide.mp4"], browsers=browsers))
    assert not browsers.requests


async def test_community_with_pictures(make_job, samples):
    browsers = Tube()
    job = make_job("youtube", "community", "Heute Abend!\n\nWer ist dabei?", [samples / "wide.jpg", samples / "square.png"], browsers=browsers)
    result = await publish(job)
    assert result.url == "https://www.youtube.com/post/UgkxNEW_1-a" and result.warnings == []
    assert job.state["committed"] == 1
    [body] = sent(browsers)
    assert body["files"] == 2 and body["text"].split() == "Heute Abend! Wer ist dabei?".split()


async def test_community_link_and_single_picture_site(make_job, samples):
    browsers = Tube(answer=(200, {"actions": [{"post": {"postId": "UgkxFROM_THE-ANSWER"}}]}))
    job = make_job(
        "youtube", "community", "NOLINK", [samples / "wide.jpg", samples / "tall.jpg"], link="https://example.com", options={"channel": "UConeimage0"}, browsers=browsers,
    )
    result = await publish(job)
    assert result.url == "https://www.youtube.com/post/UgkxFROM_THE-ANSWER" and len(result.warnings) == 2
    assert sent(browsers) == [{"text": "NOLINK\nhttps://example.com", "files": 1}]
    assert any("/channel/UConeimage0/posts" in r for r in browsers.requests)


async def test_community_clear_no(make_job):
    browsers = Tube()
    job = make_job("youtube", "community", "LIMIT", browsers=browsers)
    with pytest.raises(Rejected, match="daily limit"):
        await publish(job)
    assert job.state["committed"] == 1 and not sent(browsers)


@pytest.mark.parametrize(("text", "message"), [("REFUSE", "Something went wrong"), ("NOLINK", "did not confirm")])
async def test_community_without_a_clear_answer_stays_open(make_job, text, message):
    job = make_job("youtube", "community", text, browsers=Tube(answer=(500, "{}")))
    with pytest.raises(RuntimeError, match=message):
        await publish(job)
    assert job.state["committed"] == 1


@pytest.mark.parametrize(("text", "url"), [("Hallo", "https://www.youtube.com/post/UgkxNEW_1-a"), ("NOLINK", "")])
async def test_community_older_posts_that_load_late(make_job, text, url):
    """They must not pass for the new one."""
    job = make_job("youtube", "community", text, options={"channel": "UCslowlist0"}, browsers=Tube())
    if url:
        assert (await publish(job)).url == url
    else:
        with pytest.raises(RuntimeError, match="did not confirm"):
            await publish(job)


def test_descriptions():
    assert all(kind["alt_text"] == "" for kind in PLATFORM.public()["types"])


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
@pytest.mark.parametrize(("post_type", "name"), [("short", "tall.mp4"), ("community", "wide.jpg"), ("poll", "")])
async def test_never_sends_by_itself(make_job, samples, mode, post_type, name):
    browsers = Tube()
    job = make_job("youtube", post_type, "Hallo", [samples / name] if name else [], mode=mode, options={"answers": ["Ja", "Nein"]}, browsers=browsers)
    with pytest.raises(StopBeforeSending) as stop:
        await publish(job)
    assert stop.value.shot and not pressed(browsers) and job.state["committed"] == 0
    assert bool(browsers.left_open) == (mode == "assist")


@pytest.mark.parametrize(("post_type", "name"), [("video", "wide.mp4"), ("community", "wide.jpg")])
async def test_signed_out(make_job, samples, post_type, name):
    with pytest.raises(NeedsLogin):
        await publish(make_job("youtube", post_type, "Hallo", [samples / name], browsers=Tube(SIGNED_OUT)))


@pytest.mark.parametrize(
    ("words", "retry"),
    [
        ("Processing abandoned. The video could not be processed.", False),
        ("Verarbeitung abgebrochen. Das Video konnte nicht verarbeitet werden.", False),
        ("Upload failed. Check your connection.", True),
        ("Hochladen fehlgeschlagen. Prüfe deine Verbindung.", True),
        ("Hochladen abgebrochen. Keine Verbindung.", True),
    ],
)
async def test_a_video_that_youtube_gave_up(make_job, samples, words, retry):
    """The words “processed” and “check” are in here too, so this looked like a finished upload."""
    browsers = Tube()
    job = make_job("youtube", "short", "Hallo", [samples / "tall.mp4"], title=f"ENDS {words}", browsers=browsers)
    with pytest.raises(DriverError, match=words[:12]) as caught:
        await publish(job)
    assert caught.value.retry is retry and not pressed(browsers) and not job.state["committed"]


@pytest.mark.parametrize("text", ["Danke @max", "Heute live! #gaming"])
async def test_the_list_of_suggestions_never_covers_the_button(make_job, text):
    browsers = Tube()
    assert (await publish(make_job("youtube", "community", text, browsers=browsers))).url and sent(browsers)[0]["text"].strip() == text


# ---------------------------------------------------------------- polls


def poll(make_job, browsers, text="Was spielen wir?", given=("Tetris", "Pong"), channel="", **more):
    return make_job("youtube", "poll", text, options={"answers": given, **({"channel": channel} if channel else {})}, browsers=browsers, **more)


@pytest.mark.parametrize("channel", [CHANNEL, "UCfull00000"])
async def test_poll_with_everything(make_job, channel):
    """The page of the replica only sends what was typed with keys, and the second one has fields that are full after 65 characters."""
    browsers = Tube()
    given = ["Jäger & Sammler", "x" * 63 + "ßü", "  Pokémon   🎮", "Menü"]
    job = poll(make_job, browsers, "Was spielen wir?\n\nHeute Abend #live", given, channel, link="https://example.com")
    result = await publish(job)
    assert result.url == "https://www.youtube.com/post/UgkxNEW_1-a" and job.state["committed"] == 1
    assert [warning.split(" shows")[0] for warning in result.warnings] == ["YouTube"]  # only the one about links
    [body] = sent(browsers)
    assert body["answers"] == ["Jäger & Sammler", "x" * 63 + "ßü", "Pokémon 🎮", "Menü"] and body["files"] == 0
    assert body["text"].split() == ["Was", "spielen", "wir?", "Heute", "Abend", "#live", "https://example.com"]


async def test_poll_with_two_answers_from_a_script(make_job):
    browsers = Tube()
    result = await publish(poll(make_job, browsers, given="Ja\nNein\n"))
    assert result.url and not result.warnings and sent(browsers) == [{"text": "Was spielen wir?", "files": 0, "answers": ["Ja", "Nein"]}]


async def test_an_answer_that_no_real_key_can_finish(make_job):
    browsers = Tube()
    job = poll(make_job, browsers, given=["Ja", "ü" * 65], channel="UCfull00000")
    with pytest.raises(PageChanged, match="cannot be typed"):
        await publish(job)
    assert job.state["committed"] == 0 and not pressed(browsers)


async def test_a_question_that_is_also_an_answer(make_job):
    result = await publish(poll(make_job, Tube(), "Pizza", given=["Pizza", "Pasta"]))
    assert result.url and not result.warnings


@pytest.mark.parametrize(("text", "channel"), [("Tetris oder Pong?", "UCnoanswers"), ("🎮 Tetris oder Pong?", "UCpictures0")])
async def test_poll_that_went_out_without_its_answers(make_job, text, channel):
    """Neither the older poll with the same answers nor the question counts."""
    job = poll(make_job, Tube(), text, channel=channel)
    result = await publish(job)
    assert result.url.endswith("/post/UgkxNEW_1-a") and "answers were not seen" in result.warnings[0] and job.state["committed"] == 1


async def test_poll_that_only_the_answer_of_the_server_confirms(make_job):
    browsers = Tube(answer=(200, {"actions": [{"post": {"postId": "UgkxFROM_THE-ANSWER"}}]}))
    result = await publish(poll(make_job, browsers, "NOLINK"))
    assert result.url.endswith("/UgkxFROM_THE-ANSWER") and len(result.warnings) == 1


@pytest.mark.parametrize(
    ("channel", "message"),
    [
        ("UCnopoll000", "add poll"), ("UConlytwo00", "only 2 answers"), ("UCcuts00000", "answers of the poll did not arrive"), ("UCforgets00", "question changed"),
    ],
)
async def test_poll_that_the_page_does_not_take(make_job, channel, message):
    browsers = Tube()
    job = poll(make_job, browsers, given=["Ja", "Nein", "Vielleicht"], channel=channel)
    with pytest.raises(PageChanged, match=message):
        await publish(job)
    assert job.state["committed"] == 0 and not pressed(browsers)


async def test_an_empty_answer_never_goes_out(make_job):
    browsers = Tube()
    job = poll(make_job, browsers, given=["Ja", "Nein"], channel="UCthree0000")
    with pytest.raises(PageChanged, match="answers of the poll did not arrive"):
        await publish(job)
    assert job.state["committed"] == 0 and not pressed(browsers)


@pytest.mark.parametrize("kind", ["community", "poll"])
async def test_an_editor_that_does_not_open_says_nothing_about_germany(make_job, monkeypatch, kind):
    monkeypatch.setattr(youtube, "EDITOR_SECONDS", 2)
    options = {"channel": "UCstuck0000", **({"answers": ["a", "b"]} if kind == "poll" else {})}
    with pytest.raises(PageChanged, match="could not find “editor”"):
        await publish(make_job("youtube", kind, "Hallo", options=options, browsers=Tube()))


async def test_poll_clear_no(make_job):
    browsers = Tube()
    job = poll(make_job, browsers, "LIMIT")
    with pytest.raises(Rejected, match="daily limit"):
        await publish(job)
    assert job.state["committed"] == 1 and not sent(browsers)


@pytest.mark.parametrize(("text", "message"), [("REFUSE", "Something went wrong"), ("NOLINK", "did not confirm")])
async def test_poll_without_a_clear_answer_stays_open(make_job, text, message):
    job = poll(make_job, Tube(answer=(500, "{}")), text)
    with pytest.raises(RuntimeError, match=message):
        await publish(job)
    assert job.state["committed"] == 1


@pytest.mark.parametrize("post_type", ["community", "poll"])
async def test_a_channel_without_the_editor(make_job, post_type):
    browsers = Tube()
    job = make_job("youtube", post_type, "Hallo", options={"channel": "UCnoeditor0", "answers": ["Ja", "Nein"]}, browsers=browsers)
    with pytest.raises(PageChanged, match="According to YouTube's own help, posts are currently not available in Germany") as caught:
        await publish(job)
    assert caught.value.shot and job.state["committed"] == 0 and not pressed(browsers)


@pytest.mark.parametrize(
    ("text", "given", "message"),
    [
        ("Na?", [], "at least 2"), ("Na?", ["Ja"], "at least 2"), ("Na?", list("abcde"), "at most 4"), ("Na?", ["Ja", " ja"], "the same"),
        ("Na?", ["Ja", "x" * 66], "1 characters too long"), ("Na?", ["Ja", "🎮" * 33], "1 characters too long"), (" ", ["Ja", "Nein"], "needs a text"),
        ("Na?", ["x" * 65, "🎮" * 32], ""),
    ],
)
async def test_editor_and_driver_refuse_the_same_polls(make_job, text, given, message):
    errors = check("youtube", "poll", {"answers": given}, text=text, link="https://example.com")["errors"]
    assert bool(errors) == bool(message) and message in " ".join(errors)
    browsers = Tube({})  # not even the page is there, so only a good poll gets as far as opening it
    with pytest.raises(DriverError) as caught:
        await publish(poll(make_job, browsers, text, given, link="https://example.com"))
    assert (type(caught.value) is Rejected) == bool(message) and bool(browsers.requests) != bool(message)


def test_a_poll_takes_no_files():
    assert check("youtube", "poll", {"answers": ["Ja", "Nein"]}, media=[1])["errors"]


def test_the_notes_tell_about_germany():
    notes = {kind["key"]: kind["note"] for kind in PLATFORM.public()["types"]}
    assert ["not available in Germany" in notes[key] and "not certain" in notes[key] for key in ("community", "poll", "video")] == [True, True, False]
