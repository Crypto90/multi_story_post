import json
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from conftest import FakeBrowsers
from meta_site import check

from castwerk.platforms import linkedin
from castwerk.platforms.base import DriverError, File, NeedsHuman, NeedsLogin, Rejected, StopBeforeSending
from castwerk.platforms.linkedin import company_name, final_text, length, measure, publish

BOX = "https://www.linkedin.com/preload/sharebox/"
PAGES = {"https://www.linkedin.com/": "linkedin.html"}


def sent(browsers):
    found = [r for r in browsers.requests if "/sent?" in r]
    return [json.loads(parse_qs(urlsplit(r.split(" ", 1)[1]).query)["body"][0]) for r in found]


@pytest.fixture
def post(make_job):
    async def run(text="", files=(), mode="auto", pages=PAGES, link="", cookies="", **options):
        jar = [dict(zip(("name", "value"), c.split("="), strict=True), domain="www.linkedin.com", path="/") for c in cookies.split()]
        browsers = FakeBrowsers(pages, jar)
        job = make_job("linkedin", "post", text, files, mode=mode, browsers=browsers, link=link, options=options)
        run.job, run.browsers = job, browsers
        result = await publish(job)
        assert job.state["committed"] == 1 and len(sent(browsers)) == 1
        return result, sent(browsers)[0]

    return run


def test_names_and_length():
    assert company_name("") == ""
    assert company_name("https://www.linkedin.com/company/my-firm/about/") == company_name("my-firm") == "my-firm"
    with pytest.raises(Rejected):
        company_name("https://www.linkedin.com/in/me/")
    assert length("ä🎉") == 3


@pytest.mark.parametrize("cookies", ["", "editor=quill lang=de"])
async def test_text_keeps_empty_lines(post, cookies):
    result, body = await post("Erste Zeile #news\nzweite\n\nneuer Absatz", link="https://example.com/a", cookies=cookies)
    assert result.url == "https://www.linkedin.com/feed/update/urn:li:share:77/" and not result.warnings
    assert body["body"] == ["Erste Zeile #news", "zweite", "", "neuer Absatz", "", "https://example.com/a"]


async def test_several_images(post, samples):
    files = [File(samples / "wide.jpg", "image", "eins"), File(samples / "tall.jpg", "image")]
    result, body = await post("Zwei Bilder", files, cookies="lang=de")
    assert body["files"] == ["wide.jpg", "tall.jpg"] and body["body"] == ["Zwei Bilder"] and "several images" in result.warnings[0]


async def test_image_with_description(post, samples):
    result, body = await post("Bild", [File(samples / "wide.jpg", "image", "Ein Testbild")])
    assert body["alt"] == "Ein Testbild" and not result.warnings
    result, body = await post("Bild", [File(samples / "wide.jpg", "image", "x" * 1001)])
    assert len(body["alt"]) == 1000 and "cut" in result.warnings[0]


async def test_crash_of_the_description_dialog(post, samples):
    result, body = await post("Bild", [File(samples / "wide.jpg", "image", "Ein Testbild")], cookies="crash=1")
    assert body["files"] == ["wide.jpg"] and body["alt"] == "" and "description" in result.warnings[0]


async def test_video_waits_for_the_upload(post, samples):
    result, body = await post("Clip", [samples / "wide.mp4"])
    assert body["files"] == ["wide.mp4"] and result.url


async def test_company_page(post, samples):
    result, body = await post("Von der Firma", [samples / "wide.jpg"], company="https://www.linkedin.com/company/my-firm/")
    assert body["company"] == "my-firm" and body["files"] == ["wide.jpg"] and result.url
    with pytest.raises(Rejected, match="does not manage"):
        await post("Hallo", company="other", pages={**PAGES, "https://www.linkedin.com/company/other/admin": "302:https://www.linkedin.com/company/other/"})


async def test_no_link_to_the_post_is_fine(post):
    result, _ = await post("NOLINK")
    assert result.url == "" and not result.warnings


async def test_waits_for_a_slow_answer(post):
    """The composer closes long before the request goes out. Closing the page then would lose the post."""
    result, _ = await post("SLOW")
    assert result.url.endswith("urn:li:share:77/")


async def test_the_own_text_is_no_message(post):
    result, body = await post("LINGER\nSomething went wrong today, this is not allowed")
    assert result.url and body["body"][1].startswith("Something went wrong")


def test_check_in_the_editor():
    link = "https://example.com"
    assert check("linkedin", "post", text="x" * 2979, link=link)["errors"] == []
    assert "together with" in check("linkedin", "post", text="x" * 2980, link=link)["errors"][0]
    assert check("linkedin", "post", text="x" * 2979 + link, link=link)["errors"] == []
    assert check("linkedin", "post", text="🎉" * 1501)["errors"]
    assert check("linkedin", "post", account={"company": "my-firm"})["errors"] == []
    assert "company page" in check("linkedin", "post", account={"company": "https://www.linkedin.com/in/me/"})["errors"][0]
    for text in ("Hallo #welt\n@ich", "Hallo"):
        assert measure("post", text, link, {}) == length(final_text(text, link))


async def test_refusals(post, samples):
    with pytest.raises(Rejected, match="duplicate"):
        await post("DUPLICATE")
    assert post.job.state["committed"] == 1
    with pytest.raises(Rejected, match="refused the file"):
        await post("Bild", [samples / "square.png"])
    with pytest.raises(Rejected, match="one video"):
        await post("Zwei", [samples / "wide.mp4", samples / "wide.jpg"])
    with pytest.raises(Rejected, match="too long"):
        await post("x" * 2990, link="https://example.com")
    assert post.job.state["committed"] == 0


@pytest.mark.parametrize(("text", "message"), [("SILENT", "did not confirm"), ("NEWBOX", "did not confirm"), ("WRONG", "Something went wrong")])
async def test_no_clear_answer_stays_uncertain(post, monkeypatch, text, message):
    monkeypatch.setattr("castwerk.platforms.linkedin.WAIT", 3)
    with pytest.raises(RuntimeError, match=message):
        await post(text)
    assert post.job.state["committed"] == 1


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(post, samples, mode):
    with pytest.raises(StopBeforeSending) as stop:
        await post("Hallo", [samples / "wide.jpg"], mode=mode)
    assert stop.value.shot and not sent(post.browsers) and post.job.state["committed"] == 0
    assert bool(post.browsers.left_open) == (mode == "assist")


async def test_signed_out_and_checkpoint(post):
    with pytest.raises(NeedsLogin):
        await post("Hallo", pages={BOX: "302:https://www.linkedin.com/login?session_redirect=x", "https://www.linkedin.com/login": "linkedin.html"})
    with pytest.raises(NeedsHuman):
        await post("Hallo", pages={BOX: "302:https://www.linkedin.com/checkpoint/challenge/x", "https://www.linkedin.com/checkpoint/": "linkedin.html"})


@pytest.mark.parametrize("names", [["wide.jpg"], ["wide.jpg", "tall.jpg"]])
async def test_never_goes_out_without_one_of_the_files(post, samples, names):
    with pytest.raises(DriverError, match="could not be uploaded"):
        await post("Hallo", [samples / name for name in names], cookies="lost=loses-one")
    assert not sent(post.browsers) and not post.job.state["committed"]


@pytest.mark.parametrize("said", ["Your video is uploading. Don't close this page.", "Dein Video wird hochgeladen. Bitte diese Seite nicht schließen."])
async def test_a_notice_does_not_cut_a_video_off(post, samples, monkeypatch, said):
    monkeypatch.setattr(linkedin, "WAIT", 2)
    result, _ = await post("Hallo", [samples / "wide.mp4"], cookies=f"said={quote(said)}")
    assert result.url


async def test_an_uploaded_video_is_no_post(post, samples, monkeypatch):
    monkeypatch.setattr(linkedin, "WAIT", 2)
    with pytest.raises(RuntimeError, match="was not created"):
        await post("BREAKS", [samples / "wide.mp4"], cookies=f"said={quote('Your video was uploaded successfully. Creating your post.')}")


def test_what_confirms_a_post():
    for toast in ("Post successful. View post", "Post shared successfully.", "Beitrag erfolgreich geteilt", "Dein Beitrag wurde veröffentlicht", "Your post is now live"):
        assert linkedin.confirms(toast), toast
    for toast in (
        "Beitrag nicht erfolgreich geteilt.", "Not successfully posted.", "Your post won't be visible. It was posted twice.", "Post unsuccessful",
        "Dein Video wurde erfolgreich hochgeladen", "Your video is uploading. Don't close this page.",
    ):
        assert not linkedin.confirms(toast), toast


async def test_a_company_called_checkpoint(post):
    result, body = await post("Hallo", company="checkpoint")
    assert result.url and body["company"] == "checkpoint"
