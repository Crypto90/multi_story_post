import asyncio
import json
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import FakeBrowsers

from castwerk.compose import check_target
from castwerk.platforms.base import File, NeedsLogin, PageChanged, Rejected, StopBeforeSending
from castwerk.platforms.kofi import PLATFORM, length, publish, to_html

PAGES = {"https://ko-fi.com/": "kofi.html"}


def sent(browsers):
    found = [r for r in browsers.requests if "/sent?" in r]
    return [json.loads(parse_qs(urlsplit(r.split(" ", 1)[1]).query)["body"][0]) for r in found]


class Answering(FakeBrowsers):
    """Ko-fi answers to a new post with this status and after this time."""

    def __init__(self, status: int, seconds: float, **more) -> None:
        super().__init__(PAGES)
        self.status, self.seconds, self.more = status, seconds, more

    @asynccontextmanager
    async def attached(self, *args, **more):
        async with super().attached(*args, **more) as context:
            async def answer(route):
                self.requests.append(f"{route.request.method} {route.request.url}")
                await asyncio.sleep(self.seconds)
                await route.fulfill(status=self.status, body="{}", **self.more)

            await context.route("**/sent?*", answer)
            yield context


@pytest.fixture
def post(make_job):
    async def run(kind, text="", files=(), mode="auto", handle="mia", pages=PAGES, title="", link="", browsers=None, **options):
        browsers = browsers or FakeBrowsers(pages)
        job = make_job("kofi", kind, text, files, mode=mode, browsers=browsers, title=title, link=link, options={"handle": handle, **options})
        run.job, run.browsers = job, browsers
        result = await publish(job)
        assert job.state["committed"] == 1 and len(sent(browsers)) == 1
        return result, sent(browsers)[0]

    return run


def test_length_and_html():
    assert length("Käse") == 4 and length("🎉") == 2
    assert to_html("Eins & <zwei>\nneue Zeile\n\nSiehe https://a.de/x?a=1&b=2.") == (
        '<p>Eins &amp; &lt;zwei&gt;<br>neue Zeile</p><p>Siehe <a href="https://a.de/x?a=1&amp;b=2">https://a.de/x?a=1&amp;b=2</a>.</p>'
    )


def test_brackets_around_and_in_a_link():
    wiki = "https://de.wikipedia.org/wiki/Stream_(Begriff)"
    assert to_html(f"({wiki})") == f'<p>(<a href="{wiki}">{wiki}</a>)</p>'
    assert to_html("Tisch <https://a.de> & (https://b.de).") == (
        '<p>Tisch &lt;<a href="https://a.de">https://a.de</a>&gt; &amp; (<a href="https://b.de">https://b.de</a>).</p>'
    )


def check(kind, text="Hallo", link="", handle="mia", **options):
    account = {"id": 1, "platform": "kofi", "label": "Me", "status": "connected", "options": {"handle": handle}}
    return check_target(None, {"title": "", "text": text, "link": link, "media": []}, account, kind, options)["errors"]


@pytest.mark.parametrize("kind, limit", [("update", 800), ("article", 40_000)])
async def test_the_editor_counts_the_link_and_emoji(post, kind, limit):
    link = "https://example.com"
    fits = "🎮" + "x" * (limit - 4 - len(link))
    assert check(kind, fits, link, title="T") == [] and "1 characters too long" in check(kind, fits + "x", link, title="T")[0]
    with pytest.raises(Rejected, match="too long"):
        await post(kind, fits + "x", link=link, title="T")
    assert "Title is too long" in check("article", title="🎮" * 36)[0] and check("article", title="🎮" * 35) == []


def test_the_editor_knows_a_wrong_name():
    assert "is not a Ko-fi name" in check("update", handle="my page")[0] and check("update", handle="https://ko-fi.com/mia") == []


def test_only_a_blog_post_takes_a_description():
    assert {kind.key: kind.alt_text for kind in PLATFORM.types} == {"update": "", "image": "", "article": "image"}


@pytest.mark.parametrize("handle", ["mia", "https://ko-fi.com/mia/", "@mia"])
async def test_update(post, handle):
    result, body = await post("update", "Danke an alle! ☕\n\nBis morgen", handle=handle, link="https://example.com")
    assert result.url == "https://ko-fi.com/mia/posts" and not result.warnings
    assert body == {"kind": "update", "text": "Danke an alle! ☕\n\nBis morgen\n\nhttps://example.com", "file": ""}


async def test_update_with_picture(post, samples):
    _, body = await post("update", "Neues Bild", [samples / "wide.jpg"])
    assert body == {"kind": "update", "text": "Neues Bild", "file": "wide.jpg"}


@pytest.mark.parametrize("audience,label", [("everyone", "Everyone (Public)"), ("supporters", "All supporters"), ("members", "Members only")])
async def test_image(post, samples, audience, label):
    result, body = await post("image", "Beschreibung", [samples / "tall.jpg"], title="Mein Bild", audience=audience)
    assert result.url == "https://ko-fi.com/mia/posts"
    assert body == {"kind": "image", "title": "Mein Bild", "text": "Beschreibung", "file": "tall.jpg", "audience": label, "later": False}


async def test_never_public_when_the_audience_cannot_be_set(post, samples):
    with pytest.raises(PageChanged, match="cannot be chosen as audience"):
        await post("image", "Nur für euch", [samples / "tall.jpg"], title="STUCK", audience="members")
    assert post.job.state["committed"] == 0 and not sent(post.browsers)


async def test_article(post, samples):
    cover = File(samples / "wide.jpg", "image", "Ein Testbild")
    result, body = await post("article", "Erster Absatz\n\nZweiter Absatz", [cover], title="Mein Titel", tags=["Kunst", "#Musik"])
    assert result.url == "https://ko-fi.com/Post/mein-titel-A1" and not result.warnings
    assert body == {
        "kind": "article", "title": "Mein Titel", "html": "<p>Erster Absatz</p><p>Zweiter Absatz</p>", "cover": "wide.jpg", "alt": "Ein Testbild", "tags": "Kunst, Musik",
    }


async def test_too_long_is_found_before_ko_fi_cuts_it(post, samples):
    cases = (
        ("update", "x" * 795, ""), ("update", "🎉" * 401, ""), ("image", "x" * 701, ""),
        ("image", "x", "t" * 51), ("article", "x", "t" * 71), ("article", "x", ""),
    )
    for kind, text, title in cases:
        with pytest.raises(Rejected):
            await post(kind, text, [samples / "wide.jpg"], title=title, link="https://example.com" if len(text) == 795 else "")
        assert post.job.state["committed"] == 0


@pytest.mark.parametrize("kind", ["update", "article"])
async def test_firewall(post, kind):
    with pytest.raises(Rejected, match="firewall"):
        await post(kind, "curl https://example.com", title="Titel")
    assert post.job.state["committed"] == 1


async def test_no_answer_stays_uncertain(post, monkeypatch):
    monkeypatch.setattr("castwerk.platforms.kofi.WAIT", 3)
    with pytest.raises(RuntimeError, match="did not confirm"):
        await post("update", "SILENT")
    assert post.job.state["committed"] == 1


@pytest.mark.parametrize("kind", ["update", "image"])
async def test_a_form_that_is_gone_confirms_nothing(post, samples, monkeypatch, kind):
    monkeypatch.setattr("castwerk.platforms.kofi.WAIT", 3)
    with pytest.raises(RuntimeError, match="did not confirm"):
        await post(kind, "VANISH", [samples / "wide.jpg"], title="VANISH")
    assert post.job.state["committed"] == 1 and not sent(post.browsers)


@pytest.mark.parametrize("kind", ["update", "image"])
@pytest.mark.parametrize("status, more", [(500, {}), (302, {"headers": {"location": "https://ko-fi.com/account/login?ReturnUrl=x"}})])
async def test_a_bad_answer_stays_uncertain_although_the_form_closes(post, samples, monkeypatch, kind, status, more):
    monkeypatch.setattr("castwerk.platforms.kofi.WAIT", 3)
    with pytest.raises(RuntimeError, match="did not confirm"):
        await post(kind, "Hallo", [samples / "wide.jpg"], title="Titel", browsers=Answering(status, 0, **more))
    assert post.job.state["committed"] == 1 and len(sent(post.browsers)) == 1


async def test_a_slow_upload_is_not_cut_off(post, samples, monkeypatch):
    monkeypatch.setattr("castwerk.platforms.kofi.WAIT", 1)
    result, _ = await post("image", "Hallo", [samples / "wide.jpg"], title="Titel", browsers=Answering(200, 4))
    assert result.url == "https://ko-fi.com/mia/posts"


@pytest.mark.parametrize("kind", ["update", "article"])
async def test_the_own_text_is_no_message(post, kind):
    result, _ = await post(kind, "My shop is getting a lot of traffic right now, thank you!", title="Titel")
    assert result.url and not result.warnings


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
@pytest.mark.parametrize("kind", ["update", "image", "article"])
async def test_never_sends_by_itself(post, samples, kind, mode):
    with pytest.raises(StopBeforeSending) as stop:
        await post(kind, "Hallo", [samples / "wide.jpg"], mode=mode, title="Titel")
    assert stop.value.shot and not sent(post.browsers) and post.job.state["committed"] == 0
    assert bool(post.browsers.left_open) == (mode == "assist")


async def test_signed_out(post):
    with pytest.raises(NeedsLogin):
        await post("update", "Hallo", handle="guest")
    login = "https://ko-fi.com/account/login"
    with pytest.raises(NeedsLogin):
        await post("article", "Hallo", title="T", pages={"https://ko-fi.com/blog/editor": f"302:{login}?ReturnUrl=x", login: "kofi.html"})


async def test_wrong_name(post):
    with pytest.raises(Rejected, match="Ko-fi name"):
        await post("update", "Hallo", handle="")
    with pytest.raises(PageChanged, match="no button for a new post") as error:
        await post("update", "Hallo", handle="stranger")
    assert "belongs to the account" in error.value.hint
