import json
from urllib.parse import parse_qs

import pytest
from meta_site import Site, check

from castwerk.platforms import _meta
from castwerk.platforms.base import DriverError, NeedsHuman, NeedsLogin, PageChanged, Rejected, StopBeforeSending
from castwerk.platforms.facebook import PLATFORM, page_address, publish

ONLINE = (200, json.dumps({"data": {"story_create": {"post_id": "5", "story": {"url": "https://www.facebook.com/me/posts/pfbid5"}}}}) + '\n{"label": "more", "data": {}}')
MYPAGE = "https://www.facebook.com/mypage"


class Facebook(Site):
    def __init__(self, reply=ONLINE, scene="", cookies=(), pages=None):
        super().__init__(pages or {"https://www.facebook.com/": "facebook.html"}, {}, scene, ".facebook.com", cookies)
        self.reply = reply

    async def _answer(self, route):
        name = parse_qs(route.request.post_data).get("fb_api_req_friendly_name", [""])[0]
        self.posted.append((name, route.request.post_data))
        await self._reply(route, *(self.reply if name == "ComposerStoryCreateMutation" else (200, {"errors": [{"message": "not about the post"}]})))

    def created(self) -> list[dict]:
        return [json.loads(parse_qs(data)["variables"][0]) for name, data in self.posted if name == "ComposerStoryCreateMutation"]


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
