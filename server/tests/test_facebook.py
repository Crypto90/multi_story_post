import json
from functools import partial
from urllib.parse import parse_qs, quote

import pytest
from meta_site import Site, check

from castwerk import media
from castwerk.platforms import _meta, facebook
from castwerk.platforms.base import DriverError, File, Job, NeedsHuman, NeedsLogin, PageChanged, Rejected, StopBeforeSending
from castwerk.platforms.facebook import PLATFORM, page_address, publish

ONLINE = (200, json.dumps({"data": {"story_create": {"post_id": "5", "story": {"url": "https://www.facebook.com/me/posts/pfbid5"}}}}) + '\n{"label": "more", "data": {}}')
MYPAGE = "https://www.facebook.com/mypage"
PAGES = {"https://www.facebook.com/": "facebook.html", "https://www.facebook.com/stories/create": "facebook_story.html"}
CARD = "UzpfSVNDOjEyMw=="


def story_answer(first=CARD, bucket="1029384756", **more):
    actor = {"__typename": "User", "story_bucket": {"nodes": [{"id": bucket, "first_story_to_show": {"id": first}}]}}
    return 200, {"data": {"story_create": {"story_id": CARD, "logging_token": "x", "items": [{"story": {"id": CARD}}], "viewer": {"actor": actor}}}, **more}


def created(**story):
    return 200, {"data": {"story_create": story}}


class Facebook(Site):
    def __init__(self, reply=ONLINE, scene="", cookies=(), pages=None):
        super().__init__(pages or PAGES, {}, scene, ".facebook.com", cookies)
        self.reply = reply

    async def _answer(self, route):
        name = parse_qs(route.request.post_data).get("fb_api_req_friendly_name", [""])[0]
        self.posted.append((name, route.request.post_data))
        post = name in ("ComposerStoryCreateMutation", "StoriesCreateMutation")
        await self._reply(route, *(self.reply if post else (200, {"errors": [{"message": "not about the post"}]})))

    def created(self, name="ComposerStoryCreateMutation") -> list[dict]:
        return [json.loads(parse_qs(data)["variables"][0]) for mutation, data in self.posted if mutation == name]

    def stories(self) -> list[dict]:
        return self.created("StoriesCreateMutation")


def test_page_address():
    for value in ("mypage", "@mypage", "facebook.com/mypage/", MYPAGE, "http://m.facebook.com/mypage"):
        assert page_address(value) == MYPAGE
    assert page_address("https://www.facebook.com/profile.php?id=61550") == "https://www.facebook.com/profile.php?id=61550"
    for value in ("https://example.com/mypage", "my page", "https://facebook.com.example.org/x"):
        with pytest.raises(Rejected):
            page_address(value)


async def test_text_with_link(make_job):
    browsers = Facebook()
    job = make_job("facebook", "post", "We can't post this.\nZeile #zwei", browsers=browsers, link="https://example.com/a")
    result = await publish(job)
    assert result.url == "https://www.facebook.com/me/posts/pfbid5" and not result.warnings
    (sent,) = browsers.created()
    assert [line.strip() for line in sent["text"].splitlines() if line.strip()] == ["We can't post this.", "Zeile #zwei", "https://example.com/a"]
    assert sent["clicks"] == 1 and job.state["committed"] == 1


@pytest.mark.parametrize(("kind", "names"), [("post", ["wide.jpg", "tall.jpg", "square.png"]), ("post", ["wide.mp4"]), ("reel", ["tall.mp4"])])
async def test_media(make_job, samples, kind, names):
    browsers = Facebook(scene="stale")  # the dialog stays in the page although the post is online
    result = await publish(make_job("facebook", kind, "Hallo", [samples / name for name in names], browsers=browsers))
    assert result.url and browsers.created()[0]["media"] == len(names)


async def test_page(make_job, samples):
    browsers = Facebook()
    job = make_job("facebook", "post", "Vom Verein", [samples / "wide.jpg"], browsers=browsers, options={"page": "facebook.com/mypage"})
    result = await publish(job)
    assert result.url and job.state["committed"] == 1
    assert browsers.created() == [{"text": "Vom Verein", "media": 1, "clicks": 1, "page": True, "boosted": "false"}]


async def test_never_posts_as_somebody_else(make_job):
    browsers = Facebook(cookies=[("i_user", "99")])
    with pytest.raises(NeedsHuman, match="switched to a Page"):
        await publish(make_job("facebook", "post", "Privat", browsers=browsers))
    with pytest.raises(NeedsHuman, match="could not switch"):
        await publish(make_job("facebook", "post", "Vom Verein", browsers=Facebook(scene="not-mine"), options={"page": MYPAGE}))
    assert not browsers.created()


async def test_never_pays_for_an_advert(make_job):
    browsers = Facebook(scene="greedy", cookies=[("i_user", "99")])
    with pytest.raises(PageChanged, match="paid advert"):
        await publish(make_job("facebook", "post", "Vom Verein", browsers=browsers, options={"page": MYPAGE}))
    assert not browsers.created()


@pytest.mark.parametrize(
    ("reply", "error", "text"),
    [
        ((200, {"errors": [{"message": "x", "description": "You are temporarily blocked"}], "data": {"story_create": None}}), Rejected, "temporarily blocked"),
        ((200, 'for (;;);{"error": 1357004, "errorSummary": "Something is wrong", "errorDescription": "Please reopen"}'), RuntimeError, "Please reopen"),
        ((200, {"errors": [{"message": "A server error occured. Check server logs for details."}], "data": {"story_create": None}}), RuntimeError, "server error"),
        ((200, {"data": {"story_create": {"story": None}}}), RuntimeError, "did not say"),
        ((500, {}), RuntimeError, "500"),
        ((200, 'for (;;);{"error": 1357001, "errorSummary": "Not logged in"}'), NeedsLogin, "signed out"),
    ],
)
async def test_refused(make_job, monkeypatch, reply, error, text):
    monkeypatch.setattr(_meta, "QUIET", 1)
    job = make_job("facebook", "post", "Hallo", browsers=Facebook(reply))
    with pytest.raises(error, match=text):
        await publish(job)
    assert job.state["committed"] == (error is not NeedsLogin)


async def test_confirmation_only_on_the_page(make_job, monkeypatch):
    monkeypatch.setattr(_meta, "GRACE", 1)
    result = await publish(make_job("facebook", "post", "Hallo", browsers=Facebook((200, {}), scene="toast")))
    assert result.url == "" and not result.warnings


@pytest.mark.parametrize("scene", ["", "stale"])
async def test_no_confirmation_stays_uncertain(make_job, monkeypatch, scene):
    """Neither a closed editor nor the text in an open one is a confirmation."""
    monkeypatch.setattr(_meta, "QUIET", 2)
    monkeypatch.setattr(_meta, "GRACE", 1)
    job = make_job("facebook", "post", "Your post has been shared 100 times", browsers=Facebook((200, {}), scene=scene))
    with pytest.raises(RuntimeError, match="Facebook"):
        await publish(job)
    assert job.state["committed"] == 1


async def test_advice_is_no_refusal(make_job):
    assert (await publish(make_job("facebook", "post", "Hallo", browsers=Facebook((*ONLINE, 3), scene="advice")))).url


def test_check_in_the_editor():
    link = "https://example.com"
    assert check("facebook", "post", text="x" * 63_186, link=link)["errors"] == []
    assert "together with" in check("facebook", "post", text="x" * 63_187, link=link)["errors"][0]
    assert check("facebook", "post", text="🎮" * 31_604)["errors"]
    assert PLATFORM.measure("post", "Hallo #welt", link, {}) == len(f"Hallo #welt \n{link}")
    assert check("facebook", "post", account={"page": "mypage"})["errors"] == []
    assert "address of a Facebook Page" in check("facebook", "post", account={"page": "my page"})["errors"][0]
    notes = check("facebook", "post", {"alt": {"1": "Ein Bild"}}, media=[1])["notes"]
    assert any("descriptions" in note for note in notes)


async def test_refused_before_sending(make_job, samples):
    job = make_job("facebook", "post", "Hallo", [samples / "wide.jpg"], browsers=Facebook(scene="bad-file"))
    with pytest.raises(Rejected, match="This format is not possible"):
        await publish(job)
    with pytest.raises(Rejected, match="one video"):
        await publish(make_job("facebook", "post", "Hallo", [samples / "wide.mp4", samples / "tall.mp4"], browsers=Facebook()))
    assert job.state["committed"] == 0


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
@pytest.mark.parametrize("page", ["", MYPAGE])
async def test_never_sends_by_itself(make_job, mode, page):
    browsers = Facebook()
    job = make_job("facebook", "post", "Hallo", mode=mode, browsers=browsers, options={"page": page})
    with pytest.raises(StopBeforeSending) as stop:
        await publish(job)
    assert stop.value.shot and not browsers.created() and job.state["committed"] == 0
    assert bool(browsers.left_open) == (mode == "assist")


async def test_signed_out_and_checkpoint(make_job):
    with pytest.raises(NeedsLogin):
        await publish(make_job("facebook", "post", "Hallo", browsers=Facebook(scene="signed-out")))
    for path, error in (("login/?next=x", NeedsLogin), ("checkpoint/", NeedsHuman)):
        pages = {"https://www.facebook.com/": f"302:https://www.facebook.com/{path}", f"https://www.facebook.com/{path}": "facebook.html"}
        with pytest.raises(error):
            await publish(make_job("facebook", "post", "Hallo", browsers=Facebook(pages=pages)))


@pytest.mark.parametrize("names", [["wide.jpg"], ["wide.jpg", "tall.jpg", "square.png"]])
async def test_never_goes_out_without_one_of_the_files(make_job, samples, names):
    browsers = Facebook(scene="loses-one")
    job = make_job("facebook", "post", "Hallo", [samples / name for name in names], browsers=browsers)
    with pytest.raises(DriverError, match="couldn.t be uploaded") as caught:
        await publish(job)
    assert caught.value.retry and not browsers.created() and not job.state["committed"]


async def test_a_friendly_message_is_no_failure(make_job, samples):
    browsers = Facebook(scene="talks")
    assert (await publish(make_job("facebook", "post", "Hallo", [samples / "wide.jpg"], browsers=browsers))).url


@pytest.mark.parametrize("scene", ["", "asks"])
async def test_names_like_checkpoint_and_a_late_question(make_job, scene):
    browsers = Facebook(scene=scene)
    result = await publish(make_job("facebook", "post", "Vom Verein", browsers=browsers, options={"page": "checkpointberlin"}))
    assert result.url and len(browsers.created()) == 1


# ---------------------------------------------------------------- stories


@pytest.fixture
def story(make_job, samples, monkeypatch):
    """Build the job for a story and the site it goes to."""
    monkeypatch.setattr(facebook, "STILL", 0.3)
    monkeypatch.setattr(_meta, "QUIET", 1)

    def build(scene="", reply=None, name="tall.jpg", alt="", cookies=(), text="", **more):
        browsers = Facebook(reply or story_answer(), scene, cookies)
        file = File(samples / name, "video" if name.endswith("mp4") else "image", alt)
        return make_job("facebook", "story", text, [file], browsers=browsers, **more), browsers

    return build


@pytest.mark.parametrize(
    ("scene", "name"),
    [("", "tall.jpg"), ("", "tall.mp4"), ("old", "tall.jpg"), ("narrow", "tall.mp4"), ("canvas", "tall.jpg"), ("foreign", "tall.jpg"), ("names-only", "tall.jpg"),
     ("notice", "tall.jpg"), ("late-notice", "tall.jpg"), ("early", "tall.jpg"), ("slow", "tall.jpg"), ("led-away", "tall.jpg"),
     ("leaves-later", "tall.jpg"), ("photos-only", "tall.jpg")],
)
async def test_story(story, monkeypatch, scene, name):
    """Both layouts, a page in a language that nobody knows, and everything that may stand in the way."""
    monkeypatch.setattr(facebook, "STILL", 2.0)
    job, browsers = story(scene, name=name)
    result = await publish(job)
    (sent,) = browsers.stories()
    assert sent["name"] == name and sent["clicks"] == 1 and sent["ai"] is False and not sent["page"]
    assert sent["still"] >= 2000 and sent["shape"] == 1.78
    assert result.url == f"https://www.facebook.com/stories/1029384756/{CARD}/" and not result.warnings
    assert job.state["committed"] == 1 and any("some minutes" in line for line in job.lines) == name.endswith("mp4")


async def test_story_of_a_page(story):
    job, browsers = story(options={"page": MYPAGE})
    assert (await publish(job)).url
    assert [sent["page"] for sent in browsers.stories()] == [True]


async def test_story_never_as_somebody_else(story, monkeypatch):
    monkeypatch.setattr(facebook, "SHOWN", 1)
    monkeypatch.setattr(facebook, "signed_in", partial(_meta.signed_in, seconds=3))
    for scene, cookies, page, error in (
        ("", [("i_user", "99")], "", NeedsHuman), ("not-mine", [], MYPAGE, NeedsHuman), ("as-another", [("i_user", "55")], MYPAGE, PageChanged),
        ("no-heading", [("i_user", "99")], MYPAGE, PageChanged),
    ):
        job, browsers = story(scene, cookies=cookies, options={"page": page})
        with pytest.raises(error):
            await publish(job)
        assert not browsers.stories() and not any("stories/create" in line for line in browsers.requests)


@pytest.mark.parametrize(("scene", "cookies", "page", "who"), [
    ("drops-page", [], MYPAGE, "My  ?Page"), ("becomes-page", [], "", "your own profile"), ("", [("i_user", "55")], MYPAGE, "My  ?Page"),
])
async def test_the_page_for_stories_acts_as_somebody_else(story, scene, cookies, page, who):
    """The switch was right a moment before, or the browser acts as another Page of the same person."""
    job, browsers = story(scene, cookies=cookies, options={"page": page})
    with pytest.raises(NeedsHuman, match=f"would not post this story as .?{who}"):
        await publish(job)
    assert not browsers.stories() and job.state["committed"] == 0


@pytest.mark.parametrize(("name", "other"), [("My Page", "My Page Berlin"), ("AI", "Another Page"), ("C++", "C#"), ("🎮🔥", "🎮"), ("Story", "Another Page")])
async def test_a_name_that_only_looks_like_the_other(story, name, other):
    job, browsers = story(cookies=[("i_user", "55"), ("name", quote(name)), ("other", quote(other))], options={"page": MYPAGE})
    with pytest.raises(NeedsHuman, match="would not post this story"):
        await publish(job)
    assert not browsers.stories()


async def test_story_of_a_page_with_an_unusual_name_or_layout(story):
    for scene, name in (("", "🎮 🔥"), ("wrapped", "My Page"), ("", "Col·legi de Metges"), ("", "Café Müller | Berlin")):
        job, browsers = story(scene, cookies=[("i_user", "55"), ("name", quote(name)), ("other", quote(name))], options={"page": MYPAGE})
        assert (await publish(job)).url and len(browsers.stories()) == 1


@pytest.mark.parametrize(("scene", "error"), [("asks-again", NeedsLogin), ("checkpoint", NeedsHuman)])
async def test_a_sign_in_only_at_the_page_for_stories(story, monkeypatch, scene, error):
    job, browsers = story(scene)
    with pytest.raises(error):
        await publish(job)
    assert not browsers.stories()


async def test_story_with_label_and_description(story):
    job, browsers = story("late-alt", alt="Ein  Hund\nam Strand", options={"ai_label": True}, link="https://example.com")
    result = await publish(job)
    (sent,) = browsers.stories()
    assert sent["ai"] is True and sent["alt"] == "Ein Hund am Strand"
    assert result.warnings == ["Facebook's website has no links in stories, so the link was left out."]


@pytest.mark.parametrize("scene", ["no-label", "other-switch", "robot-name", "stubborn", "forgets", "foreign-label"])
async def test_story_never_without_the_label(story, scene):
    job, browsers = story(scene, options={"ai_label": True})
    with pytest.raises(PageChanged, match="AI label"):
        await publish(job)
    assert not browsers.stories() and job.state["committed"] == 0


async def test_story_leaves_other_switches_alone(story):
    job, browsers = story("robot-name")
    assert not (await publish(job)).warnings
    assert browsers.stories()[0]["instagram"] is False


@pytest.mark.parametrize(("scene", "label", "warnings"), [("labelled", False, 0), ("stuck-label", True, 1)])
async def test_story_with_a_label_nobody_wanted(story, scene, label, warnings):
    job, browsers = story(scene)
    assert len((await publish(job)).warnings) == warnings
    assert browsers.stories()[0]["ai"] is label


@pytest.mark.parametrize("scene", ["no-alt", "short-alt", "alt-covers", "no-done", "bare", "foreign"])
async def test_story_without_the_description(story, scene):
    """The last button next to the description must never be the one that sends the story."""
    job, browsers = story(scene, alt="Ein Hund am Strand", mode="rehearse")
    with pytest.raises(StopBeforeSending):
        await publish(job)
    assert not browsers.stories() and any("description" in line for line in job.lines)


async def test_story_cuts_a_long_description(story):
    job, browsers = story(alt="x" * 1001)
    assert "cut after 1000" in (await publish(job)).warnings[0]
    assert browsers.stories()[0]["alt"] == "x" * 1000


@pytest.mark.parametrize(
    ("scene", "name", "error", "text"),
    [
        ("wrong-file", "tall.jpg", Rejected, "not supported"),
        ("upload-breaks", "tall.mp4", DriverError, "couldn.t be uploaded"),
        ("offline", "tall.jpg", DriverError, "currently offline"),
        ("photos-only", "tall.mp4", PageChanged, "only photos"),
        ("never-there", "tall.jpg", PageChanged, "page for new stories"),
        ("covered", "tall.jpg", PageChanged, "did not react"),
        ("signed-out", "tall.jpg", NeedsLogin, "signed out"),
    ],
)
async def test_story_refused_before_sending(story, scene, name, error, text):
    job, browsers = story(scene, name=name)
    with pytest.raises(error, match=text) as caught:
        await publish(job)
    assert not browsers.stories() and job.state["committed"] == 0
    assert caught.value.retry == (scene in ("upload-breaks", "offline"))


async def test_story_that_never_gets_ready(story, monkeypatch):
    monkeypatch.setattr(Job, "patience", 3)
    job, browsers = story("stuck", name="tall.mp4")
    with pytest.raises(PageChanged, match="stayed disabled"):
        await publish(job)
    monkeypatch.setattr(facebook, "REST", 5)
    moving, other = story("restless")
    with pytest.raises(DriverError, match="come to rest") as caught:
        await publish(moving)
    assert caught.value.retry and not browsers.stories() and not other.stories()
    assert not job.state["committed"] and not moving.state["committed"]


@pytest.mark.parametrize("scene", ["nothing", "share-anyway"])
async def test_story_file_that_does_not_arrive(story, monkeypatch, scene):
    """The pictures of the tiles are no sign of the file."""
    monkeypatch.setattr(facebook, "ARRIVAL", 3)
    monkeypatch.setattr(facebook, "REST", 2)
    job, browsers = story(scene)
    with pytest.raises(PageChanged, match="did not appear"):
        await publish(job)
    assert not browsers.stories() and job.state["committed"] == 0


@pytest.mark.parametrize(
    ("scene", "reply", "text"),
    [
        ("silent", None, "did not confirm"),  # the page moves on although nothing was sent
        ("says-posted", None, "did not confirm"),
        ("", (0,), "connection"),
        ("early", (0,), "connection"),
        ("", (500, {}), "500"),
        ("", (200, "<html>"), "did not say"),
        ("", (200, {"data": {"story_create": None}, "errors": [{"message": "x", "description": "Something went wrong"}]}), "went wrong"),
        ("", created(logging_token="x", items=[]), "did not say"),
        ("", created(items=[{"story": None}]), "did not say"),
        ("", story_answer(errors=[{"message": "You are temporarily blocked"}]), "a new story and an error"),
    ],
)
async def test_story_stays_uncertain(story, monkeypatch, scene, reply, text):
    monkeypatch.setattr(facebook, "WAIT", 5)
    job, browsers = story(scene, reply)
    with pytest.raises(RuntimeError, match=text) as caught:
        await publish(job)
    assert type(caught.value) is RuntimeError and job.state["committed"] == 1
    assert len(browsers.stories()) == (scene in ("", "early"))


async def test_story_whose_photo_never_went_up(story, monkeypatch):
    """The photo is uploaded first. The editor is back, and no request for a story was ever sent."""
    job, browsers = story("photo-breaks")
    with pytest.raises(Rejected, match="couldn.t be uploaded to your story. No story was sent"):
        await publish(job)
    assert not browsers.stories() and job.state["committed"] == 1


async def test_story_refused_by_name(story):
    job, _ = story(reply=(200, {"errors": [{"message": "x", "description": "You are temporarily blocked"}], "data": {"story_create": None}}))
    with pytest.raises(Rejected, match="temporarily blocked"):
        await publish(job)
    signed_out, _ = story(reply=(200, 'for (;;);{"error": 1357001, "errorSummary": "Not logged in"}'))
    with pytest.raises(NeedsLogin):
        await publish(signed_out)
    assert not signed_out.state["committed"]


def test_story_address():
    """Only what the answer itself says is an address."""
    judge = facebook._judge_story
    assert judge(*story_answer()) == {"url": f"https://www.facebook.com/stories/1029384756/{CARD}/"}
    for answer in (
        story_answer(first="UzpfSVNDOjE="), story_answer(bucket="abc"), story_answer(bucket=None), created(story_id=CARD), created(story={"id": "7"}),
        created(items=[{"story": {"id": "a/b"}}]), created(story_id=CARD, viewer={"actor": {"story_bucket": {"nodes": []}}}),
    ):
        assert judge(*answer) == {"url": ""}


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
@pytest.mark.parametrize("page", ["", MYPAGE])
async def test_story_never_sends_by_itself(story, mode, page):
    """The page asks before it is left, which must not hold up a rehearsal."""
    job, browsers = story(alt="Ein Hund", mode=mode, link="https://example.com", options={"page": page, "ai_label": True})
    with pytest.raises(StopBeforeSending) as stop:
        await publish(job)
    assert stop.value.shot and not browsers.stories() and job.state["committed"] == 0
    assert browsers.left_open == (["https://www.facebook.com/stories/create"] if mode == "assist" else [])
    assert job.lines == ["warning: Facebook's website has no links in stories, so the link was left out."]


def test_story_in_the_editor():
    def errors(**file):
        rule = PLATFORM.type("story").rule
        return media.check(rule, [{"name": "a", "kind": "video", "width": 1080, "height": 1920, "duration": 9, "size": 1, **file}])[0]

    assert not errors() and not errors(duration=60) and "longer than 60" in errors(duration=60.2)[0] and not errors(kind="image", duration=0)
    assert "shorter than 3" in errors(duration=2.9)[0] and "longer than 60" in errors(duration=61)[0]
    assert "at least one" in check("facebook", "story")["errors"][0]
    assert "at most 1 file" in check("facebook", "story", media=[1, 2])["errors"][0]
    said = check("facebook", "story", {"alt": {"1": "x" * 1001}, "ai_label": True}, media=[1])
    assert not said["errors"] and "the text is not shown in this post type" in said["notes"] and any("cut after 1000" in note for note in said["notes"])
    assert check("facebook", "story", {"ai_label": "yes"}, media=[1])["errors"]
    assert "address of a Facebook Page" in check("facebook", "story", account={"page": "my page"}, media=[1])["errors"][0]


async def test_story_takes_one_file(make_job, samples):
    for names in ([], ["tall.jpg", "tall.mp4"]):
        with pytest.raises(Rejected, match="exactly one"):
            await publish(make_job("facebook", "story", "", [samples / name for name in names], browsers=Facebook()))
