import inspect
import json
import stat
import sys
import types
from urllib.parse import parse_qs

import pytest
from meta_site import Site, check

from castwerk.platforms import _meta, instagram
from castwerk.platforms.base import DriverError, File, NeedsHuman, NeedsLogin, PageChanged, Rejected, StopBeforeSending
from castwerk.platforms.instagram import publish

CREATE = "/api/v1/media/configure"
COMMENT = "/api/v1/web/comments/"
ONLINE = (200, {"status": "ok", "media": {"pk": "31", "id": "31_7", "code": "ABC"}})


def site(*replies, scene="", comment=(200, {"status": "ok"})):
    return Site({"https://www.instagram.com/": "instagram.html"}, {CREATE: replies or (ONLINE,), COMMENT: [comment]}, scene, ".instagram.com", [("csrftoken", "tok")])


async def test_photo_with_everything(make_job, samples):
    browsers = site(scene="popups")
    job = make_job(
        "instagram", "post", "Heute live! 🎮\n\n#gaming\nZeile @freund", [File(samples / "square.png", "image", "Ein Testbild")],
        browsers=browsers, options={"comment": "#erster & mehr"},
    )
    result = await publish(job)
    assert result.url == "https://www.instagram.com/p/ABC/" and not result.warnings
    assert job.state["committed"] == 1
    (sent,) = browsers.sent(CREATE)
    assert sent["files"] == ["square.png"] and sent["crop"] == "Original"
    assert [line.strip() for line in sent["caption"].splitlines() if line.strip()] == ["Heute live! 🎮", "#gaming", "Zeile @freund"]
    assert sent["alts"] == ["Ein Testbild"] and sent["location"] == ""
    assert not sent["threads"] and not sent["ai"]
    path, data = next(entry for entry in browsers.posted if entry[0].startswith(COMMENT))
    assert path == f"{COMMENT}31/add/" and parse_qs(data) == {"comment_text": ["#erster & mehr"]}


async def test_carousel_keeps_the_order(make_job, samples):
    browsers = site(scene="no-menu")
    files = [File(samples / "wide.jpg", "image", "eins"), File(samples / "wide.mp4", "video"), File(samples / "square.png", "image")]
    result = await publish(make_job("instagram", "carousel", "Drei", files, browsers=browsers, options={"threads": True, "ai_label": True}))
    (sent,) = browsers.sent(CREATE)
    assert sent["files"] == ["wide.jpg", "wide.mp4", "square.png"] and sent["alts"] == ["eins", ""]
    assert sent["threads"] and sent["ai"]
    assert result.url.endswith("/p/ABC/") and not result.warnings


@pytest.mark.parametrize("scene", ["popups", "only-portrait"])
async def test_reel_waits_until_it_is_processed(make_job, samples, scene):
    busy = (200, 'for (;;);{"payload": {"statusCode": 202}}')
    done = (200, 'for (;;);{"payload": {"media": {"id": "31_7", "code": "REEL"}}}')
    browsers = site(busy, busy, done, scene=scene)
    job = make_job("instagram", "reel", "", [samples / "tall.mp4"], browsers=browsers)
    result = await publish(job)
    assert result.url == "https://www.instagram.com/reel/REEL/"
    assert job.state["committed"] == 1
    assert {(sent["crop"], sent["clicks"]) for sent in browsers.sent(CREATE)} == {("9:16" if scene == "only-portrait" else "Original", 1)}


async def test_never_posts_a_square_by_accident(make_job, samples):
    browsers = site(scene="only-portrait")
    with pytest.raises(PageChanged, match="square"):
        await publish(make_job("instagram", "post", "Hallo", [samples / "wide.jpg"], browsers=browsers))
    assert not browsers.sent(CREATE)


async def test_extras_do_not_fail_the_post(make_job, samples):
    browsers = site(comment=(400, {"status": "fail"}))
    files = [File(samples / "wide.jpg", "image", "x" * 1001)]
    result = await publish(make_job("instagram", "post", "Hallo", files, browsers=browsers, options={"comment": "x"}, link="https://example.com"))
    assert result.url and len(browsers.sent(CREATE)[0]["alts"][0]) == 1000
    assert [word in warning for word, warning in zip(("description", "link", "comment"), result.warnings, strict=True)] == [True] * 3


@pytest.mark.parametrize("scene", ["", "sections"])
async def test_switches(make_job, samples, scene):
    """They may hide in closed sections of the form."""
    browsers = site(scene=scene)
    await publish(make_job("instagram", "post", "Hallo", [samples / "wide.jpg"], browsers=browsers, options={"ai_label": True}))
    (sent,) = browsers.sent(CREATE)
    assert sent["ai"] and not sent["threads"]


@pytest.mark.parametrize(
    ("scene", "options", "text"),
    [("no-ai", {"ai_label": True}, "AI label"), ("stuck-threads", {}, "off Threads"), ("odd-threads", {}, "off Threads")],
)
async def test_a_promise_that_cannot_be_kept_stops_the_post(make_job, samples, scene, options, text):
    browsers = site(scene=scene)
    job = make_job("instagram", "post", "Hallo", [samples / "wide.jpg"], browsers=browsers, options=options)
    with pytest.raises(PageChanged, match=text):
        await publish(job)
    assert not browsers.sent(CREATE) and job.state["committed"] == 0


@pytest.mark.parametrize("share", [False, True])
async def test_no_switch_for_threads(make_job, samples, share):
    """Nothing can share the post then. The words of the caption must not turn another switch into this one."""
    browsers = site(scene="no-threads")
    job = make_job("instagram", "post", "Mehr auf Threads", [samples / "wide.jpg"], browsers=browsers, options={"threads": share, "ai_label": False})
    result = await publish(job)
    assert not browsers.sent(CREATE)[0]["ai"]
    assert bool(result.warnings) == share and any("no switch for Threads" in line for line in job.lines) != share


async def test_confirmation_only_on_the_page(make_job, samples, monkeypatch):
    monkeypatch.setattr(_meta, "GRACE", 1)
    result = await publish(make_job("instagram", "post", "Hallo", [samples / "wide.jpg"], browsers=site((200, {}))))
    assert result.url == "" and not result.warnings


async def test_no_confirmation_stays_uncertain(make_job, samples, monkeypatch):
    monkeypatch.setattr(_meta, "QUIET", 1)
    job = make_job("instagram", "post", "Your post has been shared", [samples / "wide.jpg"], browsers=site((200, {}), scene="vanish"))
    with pytest.raises(RuntimeError, match="Instagram"):
        await publish(job)
    assert job.state["committed"] == 1


async def test_the_page_asks_again_after_an_error(make_job, samples, monkeypatch):
    """The first request may have arrived all the same, so a refusal of the second one proves nothing."""
    monkeypatch.setattr(_meta, "QUIET", 8)
    files = [samples / "wide.jpg"]
    assert (await publish(make_job("instagram", "post", "Hallo", files, browsers=site((500, {}), (*ONLINE, 3), scene="again")))).url
    job = make_job("instagram", "post", "Hallo", files, browsers=site((500, {}), (400, {"message": "This is a duplicate"}), scene="again"))
    with pytest.raises(RuntimeError, match="duplicate"):
        await publish(job)
    assert job.state["committed"] == 1


def test_check_in_the_editor():
    def errors(**post):
        return check("instagram", "post", media=[1], **post)["errors"]

    assert errors(text="x" * 2200) == [] and errors(text="🎮" * 1100) == []
    assert "too long" in errors(text="🎮" * 1101)[0]
    assert "too long" in errors(options={"comment": "🎮" * 1101})[0]
    assert errors(text="#a " * 5) == []
    assert "5 hashtags" in errors(text="#a " * 6)[0]
    assert "first comment" in errors(options={"comment": "#a " * 31})[0]
    assert check("instagram", "story", text="#a " * 31, media=[1])["errors"] == []
    for kind, noted in (("post", False), ("reel", True), ("story", True)):
        notes = check("instagram", kind, {"alt": {"1": "Ein Bild"}}, media=[1])["notes"]
        assert any("descriptions" in note for note in notes) == noted


@pytest.mark.parametrize(
    ("reply", "error", "text"),
    [
        ((400, {"message": "feedback_required", "feedback_message": "We limit how often you can post", "status": "fail"}), Rejected, "We limit"),
        ((400, {"message": "checkpoint_required", "status": "fail"}), NeedsHuman, "check"),
        ((403, {"message": "login_required", "status": "fail"}), NeedsLogin, "signed out"),
        ((200, 'for (;;);{"error": 1, "errorSummary": "You are temporarily blocked"}'), Rejected, "temporarily blocked"),
        ((500, {}), RuntimeError, "500"),
        ((400, {"message": "Sorry, something went wrong", "status": "fail"}), RuntimeError, "went wrong"),
    ],
)
async def test_refused(make_job, samples, monkeypatch, reply, error, text):
    monkeypatch.setattr(_meta, "QUIET", 1)
    job = make_job("instagram", "post", "Your post could not be shared", [samples / "wide.jpg"], browsers=site(reply))
    with pytest.raises(error, match=text):
        await publish(job)
    assert job.state["committed"] == (error in (Rejected, RuntimeError))


async def test_file_refused_before_sending(make_job, samples):
    job = make_job("instagram", "post", "Hallo", [samples / "wide.jpg"], browsers=site(scene="bad-file"))
    with pytest.raises(Rejected, match="could not be uploaded"):
        await publish(job)
    assert job.state["committed"] == 0
    with pytest.raises(Rejected, match="5 hashtags"):
        await publish(make_job("instagram", "post", "#a " * 31, [samples / "wide.jpg"], browsers=site()))


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(make_job, samples, mode):
    browsers = site()
    job = make_job("instagram", "post", "Hallo", [samples / "wide.jpg"], mode=mode, browsers=browsers, options={"comment": "x"})
    with pytest.raises(StopBeforeSending) as stop:
        await publish(job)
    assert stop.value.shot and not browsers.posted and job.state["committed"] == 0
    assert bool(browsers.left_open) == (mode == "assist")


async def test_signed_out_and_challenge(make_job, samples):
    files = [samples / "wide.jpg"]
    with pytest.raises(NeedsLogin):  # the login form appears under the normal address
        await publish(make_job("instagram", "post", "Hallo", files, browsers=site(scene="signed-out")))
    for address, error in (("accounts/login/", NeedsLogin), ("challenge/", NeedsHuman)):
        pages = {"https://www.instagram.com/?hl=en": f"302:https://www.instagram.com/{address}", f"https://www.instagram.com/{address}": "instagram.html"}
        with pytest.raises(error):
            await publish(make_job("instagram", "post", "Hallo", files, browsers=Site(pages)))


# ---------------------------------------------------------------- stories


def real_client():
    """The real library, when it is installed. The stub has to keep its promises."""
    return pytest.importorskip("instagrapi").Client


class Stub:
    """Same methods and parameters as instagrapi 3.2.26, checked by test_stub_is_like_the_library."""

    calls: list = []
    fail: dict = {}
    stickers: list = []
    no_link = False
    online: list = []  # what story_info finds: errors, or the polls as (id, answers). After that: what was sent

    def __init__(self, **settings):
        self.calls.append(("Client", settings))
        self.sessionid = None
        self.user_id = 7

    def _do(self, name, *values):
        self.calls.append((name, *values))
        if name in self.fail:
            raise self.fail[name]

    def load_settings(self, path, override_app_version=False):
        self._do("load_settings", path.read_text())
        self.sessionid = path.read_text()

    def dump_settings(self, path):
        self._do("dump_settings")
        path.write_text(self.sessionid)

    def login_by_sessionid(self, sessionid):
        self._do("login_by_sessionid", sessionid)
        self.sessionid = sessionid

    def photo_upload_to_story(
        self, path, caption="", upload_id="", mentions=(), locations=(), links=(), hashtags=(), stickers=(), medias=(), polls=(), **_more,
    ):
        self._do("photo", path.name, [str(link.webUri) for link in links])
        return self._story(links, polls)

    def video_upload_to_story(
        self, path, caption="", thumbnail=None, mentions=(), locations=(), links=(), hashtags=(), stickers=(), medias=(), polls=(), **_more,
    ):
        self._do("video", path.name, thumbnail.stat().st_size > 1000, [str(link.webUri) for link in links])
        return self._story(links, polls)

    def _story(self, links, polls):
        type(self).stickers = [*links, *polls]
        return types.SimpleNamespace(pk="55", id="55_7", user=types.SimpleNamespace(username="ich"), polls=polls)  # a copy of the request, like the library

    def story_info(self, story_pk, use_cache=True):
        self.calls.append(("story_info", story_pk, use_cache))
        found = self.online.pop(0) if self.online else [("901", poll.options) for poll in self.stickers if isinstance(poll, Poll)]
        if isinstance(found, Exception):
            raise found
        links = [] if self.no_link else [link for link in self.stickers if not isinstance(link, Poll)]
        return types.SimpleNamespace(polls=[types.SimpleNamespace(id=number, options=options) for number, options in found], links=links)

    def user_highlights(self, user_id, amount=0):
        self._do("user_highlights", user_id)
        return [types.SimpleNamespace(pk="9", title="Streamplan")]

    def highlight_create(self, title, story_ids, cover_story_id="", crop_rect=()):
        self._do("highlight_create", title, story_ids)

    def highlight_add_stories(self, highlight_pk, added_media_ids):
        self._do("highlight_add_stories", highlight_pk, added_media_ids)


class Link:
    def __init__(self, webUri, y=0.5168225, height=0.25875):
        if " " in webUri:
            raise ValueError("not an address")
        self.webUri, self.y, self.height = webUri, y, height


class Poll:
    def __init__(self, *, x, y, width, height, question, options):
        self.x, self.y, self.width, self.height, self.question, self.options = x, y, width, height, question, options


@pytest.fixture
def library(monkeypatch):
    module, kinds = types.ModuleType("instagrapi"), types.ModuleType("instagrapi.types")
    module.Client, kinds.StoryLink, kinds.StoryPoll, module.types = Stub, Link, Poll, kinds
    monkeypatch.setitem(sys.modules, "instagrapi", module)
    monkeypatch.setitem(sys.modules, "instagrapi.types", kinds)
    monkeypatch.setattr(Stub, "calls", [])
    monkeypatch.setattr(Stub, "fail", {})
    monkeypatch.setattr(Stub, "stickers", [])
    monkeypatch.setattr(Stub, "online", [])
    monkeypatch.setattr(instagram, "PAUSE", 0)
    return Stub


@pytest.fixture
def phone_job(make_job, tmp_path):
    (tmp_path / "1").mkdir()

    def build(files, session="7%3Asecret", **more):
        browsers = Site({}, cookies=[("sessionid", session)] if session else [], domain=".instagram.com", profiles=tmp_path)
        return make_job("instagram", "story", "", files, browsers=browsers, **more)

    return build


def names(library):
    return [call[0] for call in library.calls]


def error_class(*names_from_the_top):
    kind = Exception
    for name in names_from_the_top:
        kind = type(name, (kind,), {})
    return kind("details")


POLL = {"question": "Was  spielen wir? ", "answers": ["Tetris", " Pong"]}


def ends(sticker):
    return sticker.y - sticker.height / 2, sticker.y + sticker.height / 2


@pytest.mark.parametrize("name", ["tall.jpg", "tall.mp4"])
async def test_story_with_a_poll_and_a_link(library, phone_job, samples, name):
    job = phone_job([samples / name], link="https://twitch.tv/ich", options={**POLL, "highlight": "Neu"})
    result = await publish(job)
    assert result.url.endswith("/stories/ich/55/") and not result.warnings and job.state["committed"] == 1
    link, poll = library.stickers
    assert (poll.question, poll.options) == ("Was spielen wir?", ["Tetris", "Pong"])
    # They do not touch, and both stay clear of the bars of the app at the top and at the bottom.
    assert 0.12 < ends(link)[0] and ends(link)[1] + 0.05 < ends(poll)[0] and ends(poll)[1] < 0.82
    assert library.calls[-3:] == [("story_info", "55_7", False), ("user_highlights", 7), ("highlight_create", "Neu", ["55_7"])]


async def test_story_that_shows_up_late(library, phone_job, samples):
    late, broken = error_class("ClientError", "ClientNotFoundError", "StoryNotFound"), error_class("ClientError", "ClientConnectionError")
    library.online = [late, broken, [("901", ["A", "B", "C", "D"])]]
    result = await publish(phone_job([samples / "tall.jpg"], options={"question": "Na?", "answers": "A\nB\nC\nD"}))
    assert not result.warnings and names(library).count("story_info") == 3


@pytest.mark.parametrize(
    ("online", "looks", "words"),
    [
        ([[]] * 9, 4, "poll could not be found"), ([[(None, ["Tetris", "Pong"])]] * 9, 4, "poll could not be found"),
        ([[("901", ["Tetris"])]] * 9, 4, "poll could not be found"),
        ([error_class("ClientError", "PrivateError", "LoginRequired")] * 9, 1, "could not check its poll"),
        ([error_class("ClientError", "ClientConnectionError")] * 9, 4, "could not check its poll"),
    ],
)
async def test_story_without_its_poll_is_a_warning(library, phone_job, samples, online, looks, words):
    """It is online for certain, so it must neither fail nor go out again."""
    library.online = list(online)
    job = phone_job([samples / "tall.jpg"], options=POLL)
    result = await publish(job)
    assert result.url and words in result.warnings[0] and len(result.warnings) == 1
    assert names(library).count("photo") == 1 and names(library).count("story_info") == looks and job.state["committed"] == 1


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"question": "Na?"}, "a question, but no answers"), ({"question": "Na?", "answers": [" "]}, "a question, but no answers"),
        ({"answers": ["Ja", "Nein"]}, "answers, but no question"), ({"question": " ", "answers": ["Ja", "Nein"]}, "answers, but no question"),
        ({"question": "Na?", "answers": ["Ja"]}, "at least 2"), ({"question": "Na?", "answers": list("abcde")}, "at most 4"),
        ({"question": "Na?", "answers": ["Ja", "JA"]}, "the same"), ({"question": "Na?", "answers": ["Ja", "🎮" * 13]}, "2 characters too long"),
        ({"question": "x" * 81, "answers": ["Ja", "Nein"]}, "too long"),
        ({}, ""), ({"question": "", "answers": []}, ""), ({"question": "x" * 80, "answers": ["🎮" * 12, "Nein"]}, ""),
    ],
)
async def test_editor_and_driver_refuse_the_same_poll_stickers(library, phone_job, samples, options, message):
    errors = check("instagram", "story", options, media=[1])["errors"]
    assert bool(errors) == bool(message) and message in " ".join(errors)
    job = phone_job([samples / "tall.jpg"], options=options)
    if not message:
        assert (await publish(job)).url and len(library.stickers) == bool(options.get("answers"))
        return
    with pytest.raises(Rejected):
        await publish(job)
    assert not library.calls and job.state["committed"] == 0


async def test_story_that_lost_its_link(library, phone_job, samples, monkeypatch):
    monkeypatch.setattr(library, "no_link", True)
    result = await publish(phone_job([samples / "tall.jpg"], link="https://twitch.tv/ich", options=POLL))
    assert result.url and "link could not be found" in result.warnings[0] and len(result.warnings) == 1


def test_the_note_tells_what_is_untested():
    note = instagram.PLATFORM.type("story").note
    assert "three or four answers" in note and "not tested" in " ".join(note.split())


async def test_story_with_link_and_highlight(library, phone_job, samples, tmp_path):
    job = phone_job([samples / "tall.jpg"], link="twitch.tv/ich", options={"highlight": "streamplan "})
    result = await publish(job)
    assert result.url == "https://www.instagram.com/stories/ich/55/" and not result.warnings
    assert job.state["committed"] == 1
    assert library.calls[0] == ("Client", {"with_challenge_flow": False, "session_retry_total": 0, "delay_range": [1, 3]})
    assert ("login_by_sessionid", "7%3Asecret") in library.calls
    assert ("photo", "tall.jpg", ["https://twitch.tv/ich"]) in library.calls
    assert library.calls[-1] == ("highlight_add_stories", "9", ["55_7"])
    assert [link.y for link in library.stickers] == [0.5168225] and "story_info" not in names(library)  # nothing changes without a poll
    memory = tmp_path / "1" / "instagrapi.json"
    assert stat.S_IMODE(memory.stat().st_mode) == 0o600

    # The next story continues as the same device and does not sign in again.
    library.calls.clear()
    await publish(phone_job([samples / "tall.mp4"], options={"highlight": "Neu"}))
    assert "login_by_sessionid" not in names(library) and names(library)[1] == "load_settings"
    assert ("video", "tall.mp4", True, []) in library.calls
    assert library.calls[-1] == ("highlight_create", "Neu", ["55_7"])


async def test_broken_highlight_does_not_fail_the_story(library, phone_job, samples):
    library.fail = {"user_highlights": RuntimeError("no archive")}
    result = await publish(phone_job([samples / "tall.jpg"], options={"highlight": "Neu"}))
    assert result.url and "no archive" in result.warnings[0]


@pytest.mark.parametrize(
    ("chain", "expected", "committed"),
    [
        (("ClientError", "PrivateError", "ChallengeError", "ChallengeRequired"), NeedsHuman, 0),
        (("ClientError", "PrivateError", "LoginRequired"), NeedsLogin, 0),
        (("ClientError", "PrivateError", "FeedbackRequired"), Rejected, 1),
        (("ClientError", "PrivateError", "PleaseWaitFewMinutes"), Rejected, 1),
        (("ClientError", "PrivateError", "PhotoNotUpload"), instagram.DriverError, 0),
    ],
)
async def test_story_refused(library, phone_job, samples, chain, expected, committed):
    library.fail = {"photo": error_class(*chain)}
    job = phone_job([samples / "tall.jpg"])
    with pytest.raises(expected) as caught:
        await publish(job)
    assert type(caught.value) is expected and job.state["committed"] == committed
    assert names(library).count("photo") == 1


@pytest.mark.parametrize("chain", [("ClientError", "ClientConnectionError"), ("PhotoNotUpload", "PhotoConfigureError", "PhotoConfigureStoryError")])
async def test_story_stays_uncertain(library, phone_job, samples, chain):
    library.fail = {"photo": error_class(*chain)}
    job = phone_job([samples / "tall.jpg"])
    with pytest.raises(Exception) as caught:
        await publish(job)
    assert not isinstance(caught.value, instagram.DriverError) and job.state["committed"] == 1


async def test_story_problems_before_sending(library, phone_job, samples):
    for job, expected in (
        (phone_job([samples / "tall.jpg"], session=""), NeedsLogin),
        (phone_job([samples / "tall.jpg"], link="not an address"), Rejected),
        (phone_job([samples / "tall.jpg"], mode="assist"), Rejected),
        (phone_job([samples / "tall.jpg"], mode="rehearse"), StopBeforeSending),
        (phone_job([samples / "tall.jpg"], mode="rehearse", options=POLL), StopBeforeSending),
        (phone_job([samples / "tall.jpg"], mode="assist", options=POLL), Rejected),
    ):
        with pytest.raises(expected):
            await publish(job)
        assert "photo" not in names(library) and job.state["committed"] == 0


def test_editor_refuses_a_story_that_is_handed_over():
    assert check("instagram", "story", media=[1])["errors"] == []
    assert "choose automatic" in check("instagram", "story", {"mode": "assist"}, media=[1])["errors"][0]
    assert check("instagram", "post", {"mode": "assist"}, media=[1])["errors"] == []


async def test_story_without_the_library(phone_job, samples, monkeypatch):
    monkeypatch.setitem(sys.modules, "instagrapi", None)
    with pytest.raises(Rejected, match="not installed"):
        await publish(phone_job([samples / "tall.jpg"]))


def test_stub_is_like_the_library():
    client = real_client()
    for name, method in inspect.getmembers(Stub, inspect.isfunction):
        if name.startswith("_"):
            continue
        real = inspect.signature(getattr(client, name)).parameters
        fake = [key for key, value in inspect.signature(method).parameters.items() if value.kind is value.POSITIONAL_OR_KEYWORD]
        assert list(real)[: len(fake)] == fake, name


def test_error_names_exist_in_the_library():
    real_client()
    from instagrapi import exceptions

    for name in {"StoryNotFound"} | instagram.SIGNED_OUT | instagram.CHECK | instagram.BLOCKED | instagram.NOT_UPLOADED | instagram.MAYBE_ONLINE:
        assert hasattr(exceptions, name), name
    assert issubclass(exceptions.PhotoConfigureStoryError, exceptions.PhotoNotUpload)


def test_the_library_sends_the_poll(monkeypatch):
    """What instagrapi makes of the stickers, without a connection."""
    client = real_client()()
    sent = []
    monkeypatch.setattr(client, "private_request", lambda path, data=None, **_more: sent.append((path, data)) or {})
    links = instagram._links("https://twitch.tv/ich", instagram.LINK_ABOVE_POLL)
    client.photo_configure_to_story("1", 1080, 1920, "", [], [], links, polls=instagram._polls(POLL))
    path, data = sent[-1]
    link, poll = json.loads(data["tap_models"])
    assert path == "media/configure_to_story/" and data["story_sticker_ids"].split(",") == ["link_sticker_default", "polling_sticker_v2"]
    assert (poll["type"], poll["question"], [tally["text"] for tally in poll["tallies"]]) == ("poll", "Was spielen wir?", ["Tetris", "Pong"])
    assert link["y"] + link["height"] / 2 < poll["y"] - poll["height"] / 2


def test_real_client_accepts_the_settings(tmp_path):
    real_client()
    memory = tmp_path / "instagrapi.json"
    session = "7%3A" + "a" * 40
    client = instagram._library().Client(with_challenge_flow=False, session_retry_total=0, delay_range=[1, 3])
    client.authorization_data = {"ds_user_id": "7", "sessionid": session}
    instagram._remember(client, memory)
    again = instagram._connect(session, memory)  # the same session needs no request
    assert again.user_id == 7 and again.android_device_id == client.android_device_id and not again.with_challenge_flow
    assert str(instagram._links("twitch.tv/ich", {})[0].webUri) == "https://twitch.tv/ich"


BUSY = (202, {"status": "fail", "message": "Transcode not finished yet."})


async def test_a_late_answer_to_the_second_request_counts(make_job, samples, monkeypatch):
    monkeypatch.setattr(_meta, "QUIET", 1.5)
    browsers = site((500, {}), (*ONLINE, 3), scene="again")
    assert (await publish(make_job("instagram", "post", "Hallo", [samples / "wide.jpg"], browsers=browsers))).url.endswith("/p/ABC/")


async def test_a_hiccup_does_not_end_the_processing_of_a_video(make_job, samples, monkeypatch):
    monkeypatch.setattr(_meta, "QUIET", 1.5)
    browsers = site((500, {}), BUSY, BUSY, BUSY, ONLINE, scene="polls")
    assert (await publish(make_job("instagram", "reel", "Hallo", [samples / "tall.mp4"], browsers=browsers))).url and len(browsers.sent(CREATE)) == 5


async def test_never_goes_out_without_one_of_the_files(make_job, samples):
    browsers = site(scene="loses-one")
    files = [samples / name for name in ("wide.jpg", "tall.jpg", "square.png")]
    with pytest.raises(DriverError, match="tall.jpg could not be uploaded"):
        await publish(make_job("instagram", "carousel", "Hallo", files, browsers=browsers))
    assert not browsers.sent(CREATE)


async def test_the_ai_label_is_not_mixed_up_with_other_switches(make_job, samples):
    browsers = site(scene="two-ai")
    await publish(make_job("instagram", "reel", "Hallo", [samples / "tall.mp4"], browsers=browsers, options={"ai_label": True}))
    assert (browsers.sent(CREATE)[0]["ai"], browsers.sent(CREATE)[0]["voice"]) == (True, "false")
    browsers = site(scene="two-ai-labels")
    with pytest.raises(PageChanged, match="AI label"):
        await publish(make_job("instagram", "reel", "Hallo", [samples / "tall.mp4"], browsers=browsers, options={"ai_label": True}))
    assert not browsers.sent(CREATE)


async def test_a_description_with_several_lines(make_job, samples):
    browsers = site()
    result = await publish(make_job("instagram", "post", "Hallo", [File(samples / "wide.jpg", "image", "Zeile eins\nZeile zwei")], browsers=browsers))
    assert not result.warnings and browsers.sent(CREATE)[0]["alts"] == ["Zeile eins Zeile zwei"]


async def test_a_comment_that_hangs_does_not_hide_the_post(make_job, samples):
    browsers = site(comment=(200, {"status": "ok"}, 60))
    result = await publish(make_job("instagram", "post", "Hallo", [samples / "wide.jpg"], browsers=browsers, options={"comment": "x"}))
    assert result.url and "comment" in result.warnings[0]
