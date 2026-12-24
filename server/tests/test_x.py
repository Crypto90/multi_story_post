import json
from contextlib import asynccontextmanager
from urllib.parse import parse_qs

import pytest
from meta_site import Site, check

from castwerk.compose import check_target
from castwerk.db import Database
from castwerk.platforms import x
from castwerk.platforms.base import DriverError, File, NeedsLogin, PageChanged, Rejected, StopBeforeSending
from castwerk.platforms.x import PLATFORM, longest_part, publish, weighted_length

PAGES = {"https://x.com/compose/post": "x.html"}
API = "/i/api/graphql/"
CARDS = "/v2/cards/create.json"


def created(number: int = 42) -> tuple[int, dict]:
    user = {"result": {"core": {"screen_name": "me"}}}
    return 200, {"data": {"create_tweet": {"tweet_results": {"result": {"rest_id": str(number), "core": {"user_results": user}}}}}}


def refused(message: str, code: int) -> tuple[int, dict]:
    return 200, {"errors": [{"message": message, "code": code}], "data": {"create_tweet": {}}}


DUPLICATE = refused("Authorization: Status is a duplicate. (187)", 187)


def with_card(name: str = "poll2choice_text_only") -> tuple[int, dict]:
    status, body = created()
    body["data"]["create_tweet"]["tweet_results"]["result"]["card"] = {"legacy": {"name": name}}
    return status, body


def site(*answers, scene=""):
    return Site(PAGES, {API: answers or [created()]}, scene, ".x.com")


class PollSite(Site):
    """Another address takes the poll first. Its answer holds what the post has to name."""

    def __init__(self, *answers, scene="", page="x.html", card=(200, {"card_uri": "card://77", "status": "OK"})):
        super().__init__({"https://x.com/compose/post": page}, {API: answers or [with_card()], CARDS: [card]}, scene, ".x.com")

    @asynccontextmanager
    async def attached(self, account_id: int, keep_open: bool = False):
        async with super().attached(account_id, keep_open) as context:
            await context.route("https://caps.x.com/**", self._answer)
            yield context

    def poll(self) -> tuple[list[str], int]:
        """The answers and the minutes that were sent."""
        (body,) = (data for path, data in self.posted if path == CARDS)
        card = json.loads(parse_qs(body)["card_data"][0])
        answers = [value for name, value in card.items() if name.endswith("_label")]
        assert card["twitter:card"] == f"poll{len(answers)}choice_text_only"
        return answers, card["twitter:long:duration_minutes"]


BOTH = pytest.mark.parametrize("page", ["x.html", "x_new.html"])


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(x, "WAIT", 4)
    monkeypatch.setattr(x, "PREVIEW_SECONDS", 3)
    monkeypatch.setattr(x, "OPEN_SECONDS", 1)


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


async def test_the_button_on_the_page_opens_the_editor(make_job, quick):
    """The address alone does not always do it."""
    assert (await publish(make_job("x", "post", "Hallo", browsers=site(scene="closed")))).url
    browsers = PollSite(scene="closed")
    await publish(make_job("x", "poll", "Hallo?", browsers=browsers, options={"answers": ["Ja", "Nein"]}))
    assert browsers.poll() == (["Ja", "Nein"], 1440)


async def test_no_editor_at_all(make_job, quick, monkeypatch):
    find = x.Web.find
    monkeypatch.setattr(x.Web, "find", lambda self, name, seconds=20, **more: find(self, name, min(seconds, 2), **more))
    job = make_job("x", "post", "Hallo", browsers=site(scene="no-editor"))
    with pytest.raises(PageChanged, match="could not find “text”"):
        await publish(job)
    assert job.state["committed"] == 0


async def test_the_new_editor_has_a_twin_on_home(make_job, quick):
    """It has no test ids, and the page behind it has a field and buttons with the same names."""
    browsers = PollSite(page="x_new.html")
    result = await publish(make_job("x", "post", "Hallo #welt", browsers=browsers))
    assert result.url == "https://x.com/me/status/42" and browsers.sent(API)[0]["text"].strip() == "Hallo #welt"


# ---------------------------------------------------------------- polls


@pytest.mark.parametrize(
    ("text", "options", "media", "words"),
    [
        ("Friday?", {}, [], "at least 2 answers"),
        ("Friday?", {"answers": ["a", "b", "c", "d", "e"]}, [], "at most 4 answers"),
        ("Friday?", {"answers": ["a", "x" * 26]}, [], "1 characters too long (limit 25)"),
        ("Friday?", {"answers": ["a", "👨‍👩‍👧‍👦" * 3]}, [], "8 characters too long (limit 25)"),  # 11 for each in this field, but only 2 in a text
        ("Friday?\n---\nOr later?", {"answers": ["a", "b"]}, [], "a single post here"),
        ("", {"answers": ["a", "b"]}, [], "needs a text"),
        ("x" * 281, {"answers": ["a", "b"]}, [], "too long"),
        ("Friday?", {"answers": ["a", "b"]}, [1], "takes no media"),
        ("Friday?", {"answers": ["a", "b"], "duration": "20160"}, [], "not a valid choice"),
    ],
)
async def test_the_editor_and_the_driver_refuse_the_same_polls(make_job, samples, text, options, media, words):
    assert words in " / ".join(check("x", "poll", options, media=media, text=text)["errors"])
    browsers = PollSite()
    job = make_job("x", "poll", text, [samples / "wide.jpg"] if media else [], browsers=browsers, options=options)
    with pytest.raises(Rejected):
        await publish(job)
    assert not browsers.requests and job.state["committed"] == 0


async def test_a_refused_card_is_no_proof_that_nothing_went_out(make_job, quick):
    """The page goes on although the poll was refused, and nobody knows what became of the post."""
    browsers = PollSite((500, "{}"), card=(400, {"errors": [{"message": "The choice is too long", "code": 131}]}), scene="sends-anyway")
    with pytest.raises(RuntimeError, match="did not confirm"):
        await publish(make_job("x", "poll", "Hi?", browsers=browsers, options={"answers": ["a", "b"]}))
    assert len(browsers.sent(API)) == 1


def test_a_poll_that_fits():
    for given in (["a", "b"], ["x" * 25, "🎉" * 12, "c", "d"], ["Ja, twitch.tv/me", "日" * 25]):
        assert check("x", "poll", {"answers": given, "duration": "5"}, text="x" * 256, link="https://example.com")["errors"] == []


@BOTH
async def test_poll(make_job, quick, page):
    browsers = PollSite(with_card("poll3choice_text_only"), page=page)
    job = make_job("x", "poll", "Stream on Friday? 🎮", browsers=browsers, link="https://twitch.tv/me", options={"answers": ["Yes", "No 🎉", "  Maybe   later "]})
    result = await publish(job)
    assert result.url == "https://x.com/me/status/42" and not result.warnings and job.state["committed"] == 1
    assert browsers.poll() == (["Yes", "No 🎉", "Maybe later"], 1440)
    (sent,) = browsers.sent(API)
    assert sent["text"].split() == ["Stream", "on", "Friday?", "🎮", "https://twitch.tv/me"] and sent["variables"] == {"card_uri": "card://77"}


@pytest.mark.parametrize("minutes", [int(value) for value, _ in x.LENGTHS])
async def test_every_length(make_job, quick, minutes):
    """X locks the hours at 7 days. The stand-in also changes the minutes by itself when everything is 0."""
    browsers = PollSite(with_card("poll4choice_text_only"))
    await publish(make_job("x", "poll", "Hi?", browsers=browsers, options={"answers": ["a", "b", "c", "d"], "duration": str(minutes)}))
    assert browsers.poll() == (["a", "b", "c", "d"], minutes)


@pytest.mark.parametrize("scene", ["boxes", "nameless-boxes"])
async def test_the_boxes_in_the_new_editor(make_job, quick, scene):
    """The way to set the length does not depend on the editor."""
    browsers = PollSite(page="x_new.html", scene=scene)
    await publish(make_job("x", "poll", "Hi?", browsers=browsers, options={"answers": ["a", "b"], "duration": "720"}))
    assert browsers.poll() == (["a", "b"], 720)


@pytest.mark.parametrize(("scene", "given"), [("four", ["a", "b", "c"]), ("four", ["a", "b"]), ("foreign", ["a", "b"])])
async def test_other_fields_and_words(make_job, quick, scene, given):
    browsers = PollSite(created(), page="x_new.html", scene=scene)
    assert (await publish(make_job("x", "poll", "Hi?", browsers=browsers, options={"answers": given}))).url
    assert browsers.poll() == (given, 1440)


@pytest.mark.parametrize(
    ("page", "scene", "duration", "mode", "chosen"),
    [
        *(("x_new.html", "", "4320", *how) for how in (("auto", ""), ("rehearse", "auto"), ("rehearse", ""), ("assist", ""))),
        *(("x_new.html", scene, "1440", mode, "") for scene in ("three-days", "no-length") for mode in ("auto", "assist")),
        *(("x.html", "stubborn", "60", mode, "") for mode in ("auto", "assist")),
    ],
)
async def test_a_length_that_cannot_be_set(make_job, quick, page, scene, duration, mode, chosen):
    """Automatic mode sends nothing, and its rehearsal says so. A person can set the length by hand."""
    browsers = PollSite(page=page, scene=scene)
    job = make_job("x", "poll", "Hi?", mode=mode, browsers=browsers, options={"answers": ["a", "b"], "duration": duration, "mode": chosen})
    name = dict(x.LENGTHS)[duration]
    if "auto" in (mode, chosen):
        with pytest.raises(PageChanged, match=f"cannot set the poll to {name}") as error:
            await publish(job)
        assert ("1 day" in error.value.hint) == (duration != x.DAY)
    else:
        with pytest.raises(StopBeforeSending):
            await publish(job)
        assert job.lines == [f"warning: Castwerk could not set the length of the poll. Set it to {name} yourself before you press the button."]
    assert not browsers.posted and job.state["committed"] == 0


async def test_a_layer_over_the_small_buttons(make_job, quick):
    browsers = PollSite(scene="covered")
    await publish(make_job("x", "poll", "Hi?", browsers=browsers, options={"answers": ["a", "b", "c"]}))
    assert browsers.poll()[0] == ["a", "b", "c"]


@pytest.mark.parametrize(
    ("scene", "words"),
    [
        ("no-poll", "could not find “poll button”"), ("no-more", "could not find “poll add”"), ("forgets-text", "the text changed"),
        ("forgets-answer", "did not take the answers"),
    ],
)
async def test_never_without_a_part_of_the_poll(make_job, quick, monkeypatch, scene, words):
    find = x.Web.find
    monkeypatch.setattr(x.Web, "find", lambda self, name, seconds=20, **more: find(self, name, min(seconds, 2), **more))
    enabled = x.Web.enabled

    async def ready(self, name, seconds, *more):  # X itself would keep the button disabled, but the driver may not rely on that
        await self.page.evaluate("send.setAttribute('aria-disabled', false)")
        return await enabled(self, name, 5, *more)

    monkeypatch.setattr(x.Web, "enabled", ready)
    browsers = PollSite(scene=scene)
    job = make_job("x", "poll", "Stream on Friday?", browsers=browsers, options={"answers": ["a", "b", "c"]})
    with pytest.raises(PageChanged, match=words):
        await publish(job)
    assert not browsers.posted and job.state["committed"] == 0


@BOTH
@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_a_poll_is_never_sent_by_itself(make_job, quick, mode, page):
    browsers = PollSite(page=page)
    job = make_job("x", "poll", "Hi?", mode=mode, browsers=browsers, options={"answers": ["a", "b"]})
    with pytest.raises(StopBeforeSending) as stop:
        await publish(job)
    assert stop.value.shot and not browsers.posted and not job.lines and job.state["committed"] == 0
    assert bool(browsers.left_open) == (mode == "assist")


@pytest.mark.parametrize(
    ("scene", "reply", "warnings"),
    [
        ("", created(), 0), ("", with_card("summary"), 0), ("drops-poll", with_card(), 0), ("drops-poll", created(), 1), ("drops-poll", with_card("summary"), 1),
        ("", with_card("poll3choice_text_only"), 1),
    ],
)
async def test_a_post_that_lost_its_poll(make_job, quick, scene, reply, warnings):
    """The post is online, so this is a warning. The answer or the request proves the poll."""
    result = await publish(make_job("x", "poll", "Hi?", browsers=PollSite(reply, scene=scene), options={"answers": ["a", "b"]}))
    assert result.url and len(result.warnings) == warnings and all("poll" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    ("card", "reply", "error", "words"),
    [
        ((400, {"errors": [{"message": "The choice is too long", "code": 131}]}), None, Rejected, "choice is too long"),
        ((500, {"errors": [{"message": "Internal error", "code": 131}]}), None, RuntimeError, "About the poll it says: Internal error"),
        ((500, "{}"), None, RuntimeError, "did not confirm"),
        (None, DUPLICATE, Rejected, "duplicate|already said"),
        (None, (500, "{}"), RuntimeError, "did not confirm"),
        (None, (200, {"data": {"create_tweet": {"tweet_results": {"rest_id": "42"}}}}), RuntimeError, "did not confirm"),  # an id alone was seen without any post
    ],
)
async def test_what_x_says_about_a_poll(make_job, quick, card, reply, error, words):
    browsers = PollSite(*([reply] if reply else []), **({"card": card} if card else {}), page="x_new.html" if reply and error is RuntimeError else "x.html")
    job = make_job("x", "poll", "Hi?", browsers=browsers, options={"answers": ["a", "b"]})
    with pytest.raises(error, match=words):
        await publish(job)
    assert job.state["committed"] == 1 and len(browsers.sent(API)) == bool(reply)
