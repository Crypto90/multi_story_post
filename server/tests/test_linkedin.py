import asyncio
import json
from contextlib import suppress
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from conftest import FakeBrowsers
from meta_site import check
from pdfs import PLAIN

from castwerk.compose import check_target
from castwerk.media import Pipeline
from castwerk.platforms import linkedin
from castwerk.platforms.base import DriverError, File, Job, NeedsHuman, NeedsLogin, PageChanged, Rejected, StopBeforeSending
from castwerk.platforms.linkedin import company_name, final_text, length, measure, publish

BOX = "https://www.linkedin.com/preload/sharebox/"
PAGES = {"https://www.linkedin.com/": "linkedin.html"}
NEW = {"https://www.linkedin.com/": "linkedin_new.html"}  # the composer of 2026
LINK = "https://example.com/a"


def sent(browsers):
    found = [r for r in browsers.requests if "/sent?" in r]
    return [json.loads(parse_qs(urlsplit(r.split(" ", 1)[1]).query)["body"][0]) for r in found]


@pytest.fixture
def post(make_job):
    async def run(text="", files=(), mode="auto", pages=PAGES, link="", cookies="", kind="post", title="", **options):
        jar = [dict(zip(("name", "value"), c.split("="), strict=True), domain="www.linkedin.com", path="/") for c in cookies.split()]
        browsers = FakeBrowsers(pages, jar)
        job = make_job("linkedin", kind, text, files, mode=mode, browsers=browsers, link=link, title=title, options=options)
        run.job, run.browsers = job, browsers
        result = await publish(job)
        assert job.state["committed"] == 1 and len(sent(browsers)) == 1
        return result, sent(browsers)[0]

    return run


@pytest.fixture
def pdf(tmp_path):
    (tmp_path / "slides.pdf").write_bytes(PLAIN)  # two pages
    return File(tmp_path / "slides.pdf", "document")


@pytest.fixture(autouse=True)
def no_hold(monkeypatch):
    monkeypatch.setattr(linkedin, "HOLD", 0)


@pytest.fixture
def quick(monkeypatch):
    """For the tests that wait for something that never comes."""
    for name, seconds in (("WAIT", 3), ("OPEN", 2), ("READ", 3), ("CARD", 3), ("HOLD", 0), ("PAUSE", 0.5)):
        monkeypatch.setattr(linkedin, name, seconds)
    monkeypatch.setattr(Job, "patience", property(lambda _job: 4))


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
    with pytest.raises(DriverError, match="did not take a file: Upload failed") as failed:
        await post("Bild", [samples / "square.png"])
    assert failed.value.retry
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


@pytest.mark.parametrize("cookies", ["", "bare=1", "lang=xx"])
async def test_new_layout(post, cookies):
    result, body = await post("Erste Zeile #news\n\nneuer Absatz", link=LINK, pages=NEW, cookies=cookies)
    assert "/feed/update/urn:li:" in result.url and result.url.endswith(("share:77/", "activity:78/")) and not result.warnings
    assert body["body"] == ["Erste Zeile #news", "", "neuer Absatz", "", LINK] and body["path"] == "/preload/sharebox/"


async def test_new_layout_takes_pictures(post, samples):
    result, body = await post("Bild", [File(samples / "wide.jpg", "image", "Ein Testbild")], pages=NEW, cookies="bare=1 toast=0")
    assert body["files"] == ["wide.jpg"] and body["alt"] == "Ein Testbild" and result.url.endswith("urn:li:share:77/") and not result.warnings
    _, body = await post("Bilder", [samples / "wide.jpg", samples / "tall.jpg"], pages=NEW, cookies="inmenu=1 window=0")
    assert body["files"] == ["wide.jpg", "tall.jpg"]


async def test_new_layout_video_and_company_page(post, samples):
    result, body = await post("Clip", [samples / "wide.mp4"], pages=NEW, company="my-firm")
    assert body["files"] == ["wide.mp4"] and body["company"] == "my-firm" and result.url
    with pytest.raises(Rejected, match="did not take a file.*not supported"):
        await post("Bild", [samples / "square.png"], pages=NEW)
    assert not sent(post.browsers) and not post.job.state["committed"]


@pytest.mark.parametrize("start", ["compose", "feed"])
async def test_new_layout_at_its_own_address(post, quick, start):
    result, body = await post("Hallo", pages=NEW, cookies=f"start={start}")
    assert body["path"] == "/sharing/compose" and result.url


async def test_new_layout_refuses_or_says_nothing(post, quick):
    with pytest.raises(Rejected, match="duplicate"):
        await post("DUPLICATE", pages=NEW)
    # The posts of other people in the feed and a link to an older post prove nothing.
    for text, message in (("SILENT", "did not confirm"), ("OLDER", "did not confirm"), ("TROUBLE", "Something went wrong")):
        with pytest.raises(RuntimeError, match=message):
            await post(text, pages=NEW)
        assert post.job.state["committed"] == 1


async def test_a_message_about_another_post_proves_nothing(post, quick):
    for text in ("OTHERS", "PROCESSING"):
        with pytest.raises(RuntimeError, match="did not confirm"):
            await post(text, pages=NEW)
    assert (await post("SHORT", pages=NEW))[0].url.endswith("activity:78/")
    result, _ = await post("NOISE", pages=NEW, cookies="toast=0")  # the window says that the post is online, whatever else fails
    assert result.url.endswith("share:77/")


@pytest.mark.parametrize("mode", ["auto", "rehearse"])
async def test_never_writes_into_a_private_conversation(post, quick, mode):
    """Enter would send the text to that person, even in a rehearsal."""
    with suppress(StopBeforeSending):
        _, body = await post("Eins\n\nZwei", pages=NEW, cookies="busyfeed=1", mode=mode)
        assert body["body"] == ["Eins", "", "Zwei"]
    assert not any("/private" in line for line in post.browsers.requests)


async def test_a_composer_that_is_no_window(post, pdf, quick):
    _, body = await post("Hallo\nWelt", pages=NEW, cookies="plain=1", link=LINK)
    assert body["body"] == ["Hallo", "Welt", "", LINK]
    with pytest.raises(PageChanged, match="no button for documents"):  # nobody has described where it is there
        await post("Hallo", [pdf], pages=NEW, cookies="plain=1 comment=1", kind="document", title="Folien")
    assert not sent(post.browsers)


@pytest.mark.parametrize(("cookies", "more"), [
    ("gap=2500", {}), ("plain=1", {}), ("start=feed", {}), ("wait=3000", {"company": "my-firm"}), ("wait=3000", {"company": "my-firm", "mode": "rehearse"}),
])
async def test_never_writes_a_comment(post, samples, monkeypatch, cookies, more):
    """The composer opens late, or is gone for a moment, and the only text field on the page belongs to somebody else's post."""
    monkeypatch.setattr(linkedin, "OPEN", 2)
    with suppress(StopBeforeSending):
        _, body = await post("Mein Text\nZwei", [samples / "wide.jpg"], pages=NEW, cookies=f"comment=1 {cookies}", **more)
        assert body["body"] == ["Mein Text", "Zwei"] and body["files"] == ["wide.jpg"]
    assert not any("/comment" in line for line in post.browsers.requests)


async def test_a_composer_that_nobody_can_tell_from_a_comment(post, quick):
    with pytest.raises(PageChanged, match="text"):
        await post("Hallo", pages=NEW, cookies="comment=1 plain=1 bare=1")
    assert not any("/comment" in line for line in post.browsers.requests)


async def test_a_text_that_disappears_again(post, quick):
    with pytest.raises(PageChanged, match="not in the composer any more"):
        await post("Hallo Ende", pages=NEW, cookies="empties=1", link=LINK)
    assert not sent(post.browsers) and not post.job.state["committed"]


@pytest.mark.parametrize("said", ["Preparing slides.pdf", "Subiendo slides.pdf"])
async def test_unknown_words_do_not_stop_a_document_that_arrives(post, pdf, quick, said):
    _, body = await post("Hallo", [pdf], pages=NEW, kind="document", title="Folien", cookies=f"goeson=1 alert={quote(said)}")
    assert body["slides"]["pages"] == 2


async def test_advice_does_not_stop_a_picture(post, samples, quick):
    for files, said in ((["wide.jpg"], "Tip: people like bright images."), (["wide.jpg", "tall.jpg"], "Add alternative text for everyone.")):
        _, body = await post("Hallo", [samples / name for name in files], pages=NEW, cookies=f"notice={quote(said)}")
        assert body["files"] == files


@pytest.mark.parametrize("said", [
    "tall.jpg was skipped. Images must be at least 200 pixels wide.", "tall.jpg ist leider nichts geworden", "tall.jpg: upload unsuccessful",
    "Only 1 of 2 images was uploaded.", "tall.jpg wurde beim Hochladen verworfen",
])
async def test_never_goes_on_without_a_picture_whatever_linkedin_says(post, samples, quick, said):
    with pytest.raises(DriverError, match="tall.jpg|1 of 2"):
        await post("Zwei", [samples / "wide.jpg", samples / "tall.jpg"], pages=NEW, cookies=f"skips={quote(said)}")
    assert not sent(post.browsers) and not post.job.state["committed"]


async def test_signed_out_during_the_upload(post, pdf, quick):
    with pytest.raises(NeedsLogin):
        await post("Hallo", [pdf], pages=NEW, cookies="signsout=1", kind="document", title="Folien")


async def test_other_fields_on_the_page(post, pdf, quick):
    """A comment in the feed and the search for messages look like the fields of the composer."""
    _, body = await post("Hallo", pages=NEW, cookies="busyfeed=1")
    assert body["body"] == ["Hallo"]
    _, body = await post("Hallo", [pdf], pages=NEW, cookies="busyfeed=1", kind="document", title="Folien")
    assert body["body"] == ["Hallo"] and body["slides"]["title"] == "Folien"
    _, body = await post("Hallo", pages=NEW, cookies="busyfeed=1", kind="poll", question="Tee?", answers=["Ja", "Nein"])
    assert body["body"] == ["Hallo"] and body["poll"]["question"] == "Tee?" and body["poll"]["answers"] == ["Ja", "Nein"]


async def test_the_log_names_the_author_of_a_company_post(post):
    await post("Hallo", company="my-firm")
    assert any("LinkedIn posts this as “Me”" in line for line in post.job.lines)


async def test_says_who_will_not_see_the_post(post):
    for pages in (PAGES, NEW):
        result, _ = await post("Hallo", pages=pages, cookies=f"audience={quote('Connections only')}")
        assert "“Post to Connections only”" in result.warnings[0]
    with pytest.raises(StopBeforeSending):
        await post("Hallo", pages=NEW, cookies=f"audience={quote('Connections only')}", mode="assist")
    assert "Connections only" in post.job.lines[0]


# ---------------------------------------------------------------- documents


@pytest.mark.parametrize(("pages", "cookies"), [
    (PAGES, ""), (PAGES, "lang=de"), (PAGES, "frame=1 editor=quill"), (NEW, ""), (NEW, "bare=1 deaf=2"), (NEW, "lang=xx toast=0"), (NEW, "busy=1"),
    (NEW, "deaf=1 redraw=1"), (NEW, "deaf=1 redraw=1 behind=1"), (NEW, "behind=1 busy=1"),
])
async def test_document(post, pdf, monkeypatch, pages, cookies):
    monkeypatch.setattr(linkedin, "HOLD", 0)
    monkeypatch.setattr(linkedin, "PAUSE", 2)
    result, body = await post("12 Tipps", [pdf], pages=pages, cookies=cookies, kind="document", title=" 3  gute Folien ", link=LINK)
    assert body["slides"]["name"] == "slides.pdf" and body["slides"]["title"] == "3 gute Folien" and body["slides"]["pages"] == 2
    assert body["body"] == ["12 Tipps", "", LINK] and not body["files"] and result.url and not result.warnings


async def test_document_made_of_pictures(post, samples, config, monkeypatch):
    """With a file as the core makes it, not one that was made for the test."""
    monkeypatch.setattr(linkedin, "HOLD", 0)
    path = await Pipeline(config).bind([samples / "wide.jpg", samples / "tall.jpg", samples / "wide.jpg"], linkedin.PLATFORM.type("document").rule)
    _, body = await post("Drei Bilder", [File(path, "document")], pages=NEW, kind="document", title="3")
    assert body["slides"]["pages"] == 3 and body["slides"]["title"] == "3"


@pytest.mark.parametrize("cookies", ["silentbutton=1", "nameless=1 create=1"])
async def test_document_through_the_field(post, pdf, quick, cookies):
    """“Choose file” opens no window or has another name here, but the field for the file is on the page."""
    _, body = await post("", [pdf], cookies=cookies, kind="document", title="Folien", company="my-firm")
    assert body["slides"]["pages"] == 2 and body["company"] == "my-firm" and body["body"] == [""]


@pytest.mark.parametrize(("cookies", "message"), [
    ("pages=1", "shows 1 pages, but the document has 2"), ("pages=none", "how many pages"), ("cardpages=0", "shows 0 pages"), ("deaf=99", "does not close"),
    ("stuck=1", "stayed disabled"), ("lost=1", "title of the document"), ("nothing=1", "no button for documents"), ("cut=3", "did not take the title"),
    ("link=wins", "whole document"), ("link=wins name=Folien%20%7C%20Mein%20Blog", "whole document"), ("drops=1", "whole document"),
    ("cardpages=none link=wins name=Folien%20%7C%20Mein%20Blog", "whole document"), ("cardpages=none link=wins name=Folien", "whole document"),
    ("link=wins name=Mein%20Blog%20%7C%202%20Tipps", "whole document"), ("link=wins name=example.com%20%E2%80%A2%202%20min", "whole document"),
    ("drops=1 busyfeed=1", "whole document"),
])
async def test_never_a_document_that_is_not_complete(post, pdf, quick, cookies, message):
    with pytest.raises(PageChanged, match=message) as error:
        await post("Neue Folien\n2 Seiten", [pdf], pages=NEW, cookies=cookies, kind="document", title="Folien", link=LINK)
    assert error.value.shot and not sent(post.browsers) and not post.job.state["committed"]


@pytest.mark.parametrize("cookies", ["link=wins", "drops=1"])
async def test_a_title_like_a_button_is_no_document(post, pdf, quick, cookies):
    """The word “Post” is always there."""
    with pytest.raises(PageChanged, match="whole document"):
        await post("Neue Folien", [pdf], pages=NEW, cookies=cookies, kind="document", title="Post", link=LINK)


async def test_a_card_without_the_number_of_pages(post, pdf, quick):
    _, body = await post("Neue Folien", [pdf], pages=NEW, cookies="cardpages=none", kind="document", title="Post", link=LINK)
    assert body["slides"]["pages"] == 2


@pytest.mark.parametrize(("name", "kind"), [("slides.pdf", "document"), ("wide.mp4", "post")])
async def test_the_page_stays_open_for_the_rest_of_a_file(post, pdf, samples, monkeypatch, name, kind):
    monkeypatch.setattr(linkedin, "HOLD", 3)
    started, waited = asyncio.get_running_loop().time, []
    real = linkedin._posted

    async def posted(*args):
        url = await real(*args)
        waited.append(started())
        return url

    monkeypatch.setattr(linkedin, "_posted", posted)
    await post("Hallo", [pdf if kind == "document" else samples / name], pages=NEW, kind=kind, title="Folien")
    assert started() - waited[0] >= 3


def test_large_files_get_more_time(make_job, tmp_path):
    (tmp_path / "large.pdf").write_bytes(b"x" * 2_500_000)
    assert linkedin._transfer(make_job("linkedin", "document", files=[File(tmp_path / "large.pdf", "document")])) == 20


async def test_document_that_linkedin_refuses(post, pdf, quick, monkeypatch):
    async def probe(_path):
        return {"pages": 2}

    pdf.path.write_bytes(b"%PDF-1.7\n")
    with pytest.raises(Rejected, match="this PDF is"):
        await post("", [pdf], kind="document", title="Folien")
    monkeypatch.setattr(linkedin, "probe", probe)
    for pages, message, retry in ((NEW, "not supported", False), (PAGES, "Upload failed", True)):
        with pytest.raises(DriverError, match=message) as failed:
            await post("Hallo", [pdf], pages=pages, kind="document", title="Folien")
        assert failed.value.retry is retry and not sent(post.browsers) and not post.job.state["committed"]


@pytest.mark.parametrize(("said", "error"), [
    ("Your document could not be uploaded. Please try again.", DriverError), ("Something went wrong", DriverError), ("The file is too large", Rejected),
])
async def test_document_that_fails_on_the_way(post, pdf, quick, said, error):
    with pytest.raises(DriverError, match=said) as failed:
        await post("Hallo", [pdf], pages=NEW, kind="document", title="Folien", cookies=f"alert={quote(said)}")
    assert type(failed.value) is error and not post.job.state["committed"]


async def test_a_word_about_the_upload_is_no_refusal(post, pdf, monkeypatch):
    monkeypatch.setattr(linkedin, "HOLD", 0)
    _, body = await post("Hallo", [pdf], pages=NEW, kind="document", title="Folien", cookies=f"goeson=1 alert={quote('Uploading slides.pdf')}")
    assert body["slides"]["pages"] == 2


async def test_document_needs_one_file_and_a_title(post, pdf, samples):
    for files, title in (([pdf], "x" * 59), ([pdf], " "), ([pdf, pdf], "Folien"), ([samples / "wide.jpg"], "Folien"), ([], "Folien")):
        with pytest.raises(Rejected, match="a document on LinkedIn"):
            await post("Hallo", files, kind="document", title=title)
        assert not post.browsers.requests


def test_document_in_the_editor():
    class Library:
        @staticmethod
        def one(_query, pages):
            return {"id": pages, "name": "slides.pdf", "kind": "document", "width": 400, "height": 500, "duration": 0, "size": 1000, "pages": pages}

    def errors(pages=2, title="", **options):
        account = {"id": 1, "platform": "linkedin", "status": "connected", "options": {}}
        return check_target(Library, {"title": title, "text": "", "link": "", "media": [pages]}, account, "document", options)["errors"]

    assert errors(title="Folien") == errors(title="Folien 🎉" + "x" * 49) == []
    assert "missing" in errors()[0] and "limit 58" in errors(title="x" * 59)[0] and "more than 300 pages" in errors(301, "Folien")[0]
    assert "a PDF or at least one picture" in check("linkedin", "document", title="Folien")["errors"][0]


def test_reads_the_number_of_pages():
    for said in ("Folien • 12 pages", "Zurück\n12 Seiten\nFertig", "Folien\n•\n12 pages", "12 ページ", "Folien · 12页"):
        assert linkedin.page_counts(said, "Folien") == [12], said
    assert linkedin.page_counts("3 Tipps • 12 pages", "3 Tipps") == linkedin.page_counts("3 Tipps\n12 pages", "3 Tipps") == [12]
    assert linkedin.page_counts("1 • 12 pages", "1") == [12] and linkedin.page_counts("2 • 2 pages", "2") == [2]
    assert linkedin.page_counts("0/58\nFolien 3 von 12\nabout 12 pages", "Folien") == []


def test_the_number_of_pages_belongs_to_the_title():
    for said in ("Folien • 12 pages", "Folien\n•\n12 pages", "Folien\n12 Seiten\nPost", "Me\nFolien 12 pages"):
        assert linkedin.pages_of(said, "Folien") == [12], said
    for said in ("Mein Blog | 12 Tipps\nFolien", "Folien\nexample.com • 12 min", "Anna\n12 Stunden", "Folien\nPost\n12 pages", "Meine Folien • 12 pages"):
        assert linkedin.pages_of(said, "Folien") == [], said
    assert linkedin.pages_of("3 Tipps • 12 pages", "3 Tipps") == linkedin.pages_of("3 • 12 pages", "3") == [12]


# ---------------------------------------------------------------- polls


@pytest.mark.parametrize(("pages", "cookies"), [
    (PAGES, ""), (PAGES, "lang=de"), (NEW, ""), (NEW, "bare=1 select=custom"), (NEW, "lang=xx deaf=1"),
    (NEW, "deaf=1 redraw=1"), (NEW, "latelist=1 behind=1"),
])
async def test_poll(post, monkeypatch, pages, cookies):
    monkeypatch.setattr(linkedin, "PAUSE", 1)
    given = ["Rot", "Grün 🎉", "🎉", "C++"]
    result, body = await post(
        "Rot", pages=pages, cookies=cookies, kind="poll", link=LINK, question="Welche  Farbe?", answers=given, duration="14",
    )
    assert body["poll"] == {"question": "Welche Farbe?", "answers": given, "duration": 3}
    assert body["body"] == ["Rot", "", LINK] and result.url and not result.warnings


@pytest.mark.parametrize("pages", [PAGES, NEW])
async def test_poll_with_the_text_as_the_question(post, pages):
    _, body = await post("Tee oder\nKaffee?", pages=pages, kind="poll", answers="Tee\nKaffee", duration="1")
    assert body["poll"] == {"question": "Tee oder Kaffee?", "answers": ["Tee", "Kaffee"], "duration": 0} and body["body"] == [""]
    _, body = await post("Tee?", pages=pages, kind="poll", answers=["Ja", "Nein"], link=LINK, company="my-firm")
    assert body["poll"]["duration"] == 2 and body["body"] == [LINK] and body["company"] == "my-firm"


@pytest.mark.parametrize(("cookies", "message"), [
    ("card=2", "whole poll"), ("link=wins", "whole poll"), ("short=2", "did not take the question"), ("fixed=1", "3 fields instead of 4"),
    ("durations=2", "other durations"), ("select=custom keeps=1", "duration of the poll"), ("deaf=99", "does not close"), ("nothing=1", "no button for polls"),
])
async def test_never_a_poll_that_is_not_complete(post, quick, cookies, message):
    with pytest.raises(PageChanged, match=message) as error:
        await post("Farbe? Rot, Grün oder Blau", pages=NEW, cookies=cookies, kind="poll", link=LINK, question="Farbe?", answers=["Rot", "Grün", "Blau"], duration="1")
    assert error.value.shot and not sent(post.browsers) and not post.job.state["committed"]


async def test_poll_that_does_not_fit(post, samples):
    for text, options in (
        ("x" * 141, {"answers": ["a", "b"]}), ("", {"answers": ["a", "b"]}), ("Hi", {"answers": ["a"]}), ("Hi", {}), ("Hi", {"answers": list("abcde")}),
        ("Hi", {"answers": ["a", "x" * 31]}), ("Hi", {"answers": ["a", "b"], "question": "x" * 141}), ("Hi", {"answers": ["a", "b"], "duration": "2"}),
    ):
        with pytest.raises(Rejected):
            await post(text, kind="poll", **options)
        assert not post.browsers.requests
    with pytest.raises(Rejected, match="no files"):
        await post("Hi", [samples / "wide.jpg"], kind="poll", answers=["a", "b"])


def test_poll_in_the_editor():
    def errors(text="Hi", link="", **options):
        return check("linkedin", "poll", {"answers": ["a", "b"], **options}, text=text, link=link)["errors"]

    assert errors() == errors("x" * 140, LINK) == errors("x" * 500, question="Farbe?") == errors("x" * 140, question="Farbe?", duration="3") == []
    assert len(errors("x" * 141)) == 1 and "1 characters too long (limit 140). Fill in the question" in errors("x" * 141)[0]
    assert "needs a question" in errors("", LINK)[0]
    assert "Question is too long" in errors(question="x" * 141)[0] and "not a valid choice" in errors(duration="2")[0]
    assert "at most 4" in errors(answers=list("abcde"))[0] and "limit 30" in errors(answers=["a", "x" * 31])[0]
    assert "too long (limit 3000)" in errors("x" * 2990, LINK, question="Farbe?")[0]
    assert "no media" in check("linkedin", "poll", {"answers": ["a", "b"]}, media=[1])["errors"][0]
    for options in ({}, {"question": "Farbe?"}):
        assert measure("poll", "Hallo", LINK, options) == length(linkedin.split("poll", "Hallo", LINK, options)[1])


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
@pytest.mark.parametrize("pages", [PAGES, NEW])
async def test_poll_and_document_wait_for_the_user(post, pdf, pages, mode):
    for files, extra in (([], {"kind": "poll", "answers": ["Ja", "Nein"]}), ([pdf], {"kind": "document", "title": "Folien"})):
        with pytest.raises(StopBeforeSending) as stop:
            await post("Hallo", files, pages=pages, mode=mode, **extra)
        assert stop.value.shot and not sent(post.browsers) and post.job.state["committed"] == 0
        assert bool(post.browsers.left_open) == (mode == "assist")
