import pytest
from meta_site import Site, check

from castwerk.platforms import _meta, threads
from castwerk.platforms.base import File, NeedsHuman, NeedsLogin, PageChanged, Rejected, StopBeforeSending
from castwerk.platforms.threads import final_parts, length, longest_part, publish

CREATE = "/api/v1/media/configure"
REFUSED = (400, {"status": "fail", "message": "Too many posts"})
CHALLENGE = (400, {"status": "fail", "message": "challenge_required"})


def online(code):
    return (200, {"status": "ok", "media": {"pk": "1", "code": code, "user": {"username": "ich"}}})


def site(*replies, scene=""):
    return Site({"https://www.threads.com/": "threads.html"}, {CREATE: replies or (online("A"),)}, scene, ".threads.com")


def test_length():
    assert length("Hallo 🎮") == 8
    assert longest_part("one\n---\nthree") == 5


def test_only_a_named_reason_is_a_refusal():
    for words in (
        "We limit how often you can post", "You've already shared this", "Your caption is too long", "This isn't allowed here", "You are temporarily blocked",
        "Du bist vorübergehend gesperrt", "Dein Text ist zu lang", "Das ist nicht erlaubt",
    ):
        assert _meta.REFUSED.search(words), words
    for words in (
        "Something went wrong", "Couldn't post. Try again.", "Sorry, there was a problem with your request", "The request took too long, please try again",
        "Timelimit exceeded", "Zeitlimit überschritten", "Zeitbeschränkung überschritten",
        "Time limit exceeded", "Your post is already being processed", "Das hat zu lange gedauert", "Etwas ist schiefgelaufen, versuche es erneut",
    ):
        assert not _meta.REFUSED.search(words), words


async def test_text(make_job):
    browsers = site()
    job = make_job("threads", "post", "I can't post today 🎮\n\nZeile #zwei", browsers=browsers, link="https://example.com", options={"topic": "#Gaming"})
    result = await publish(job)
    assert result.url == "https://www.threads.com/@ich/post/A" and not result.warnings
    (sent,) = browsers.sent(CREATE)
    assert [line.strip() for line in sent["text"].splitlines() if line.strip()] == ["I can't post today 🎮", "Zeile #zwei", "https://example.com"]
    assert sent["topic"] == "Gaming" and sent["clicks"] == 1 and job.state["committed"] == 1


async def test_thread_with_media(make_job, samples):
    browsers = site(online("A"), online("B"), online("C"))
    files = [File(samples / "wide.jpg", "image", "Beschreibung"), File(samples / "tall.mp4", "video")]
    job = make_job("threads", "post", "Eins\n---\nZwei\n---\nDrei", files, browsers=browsers)
    result = await publish(job)
    assert result.url.endswith("/post/A") and result.warnings == ["Image descriptions are not supported on Threads yet."]
    assert [(sent["text"], sent["files"]) for sent in browsers.sent(CREATE)] == [("Eins", ["wide.jpg", "tall.mp4"]), ("Zwei", []), ("Drei", [])]
    assert job.state["committed"] == 1


async def test_only_media(make_job, samples):
    browsers = site(scene="closed")  # the address did not open the editor
    result = await publish(make_job("threads", "post", "", [samples / "square.png"], browsers=browsers))
    assert result.url and browsers.sent(CREATE)[0]["files"] == ["square.png"]


@pytest.mark.parametrize(("reply", "text"), [(REFUSED, "Too many posts"), (CHALLENGE, "check"), ((500, {}), "500")])
async def test_thread_breaks_off(make_job, monkeypatch, reply, text):
    """The first part is online, so this must not look like a refused post."""
    monkeypatch.setattr(_meta, "QUIET", 1)
    job = make_job("threads", "post", "Eins\n---\nZwei", browsers=site(online("A"), reply))
    result = await publish(job)
    assert result.url.endswith("/post/A") and "Only the first 1 of 2 parts" in result.warnings[0] and text in result.warnings[0]
    assert job.state["committed"] == 1


@pytest.mark.parametrize(
    ("reply", "error", "text"),
    [
        (REFUSED, Rejected, "Too many posts"),
        ((429, "Slow down"), Rejected, "too many requests"),
        ((403, {"message": "Try again"}), RuntimeError, "Try again"),
        (CHALLENGE, NeedsHuman, "check"),
        ((500, {}), RuntimeError, "500"),
        ((502, "<h1>Bad gateway</h1>"), RuntimeError, "502"),
        ((400, {"status": "fail", "message": "Sorry, there was a problem with your request."}), RuntimeError, "there was a problem"),
        ((0,), RuntimeError, "connection"),
    ],
)
async def test_refused(make_job, monkeypatch, reply, error, text):
    monkeypatch.setattr(_meta, "QUIET", 1)
    job = make_job("threads", "post", "Hallo", browsers=site(reply))
    with pytest.raises(error, match=text):
        await publish(job)
    assert job.state["committed"] == (error is not NeedsHuman)


async def test_confirmation_only_on_the_page(make_job, monkeypatch):
    monkeypatch.setattr(_meta, "GRACE", 1)
    result = await publish(make_job("threads", "post", "I posted\nHallo", browsers=site((200, {}))))
    assert result.url == "" and not result.warnings


@pytest.mark.parametrize(("text", "scene"), [("Hallo", "silent"), ("Posted", "feed")])
async def test_no_confirmation_stays_uncertain(make_job, monkeypatch, text, scene):
    """A closed editor says nothing, and neither does the text of the user when it shows up in the feed."""
    monkeypatch.setattr(_meta, "QUIET", 2)
    monkeypatch.setattr(_meta, "GRACE", 1)
    job = make_job("threads", "post", text, browsers=site((500, {}), scene=scene))
    with pytest.raises(RuntimeError, match="500"):
        await publish(job)
    assert job.state["committed"] == 1


async def test_text_that_looks_like_the_login_page(make_job):
    text = "Read https://example.com/login and /challenge and /auth_platform"
    assert (await publish(make_job("threads", "post", text, browsers=site()))).url


def test_check_in_the_editor():
    link = "https://example.com"
    assert check("threads", "post", text="x" * 480, link=link)["errors"] == []
    assert "together with" in check("threads", "post", text="x" * 481, link=link)["errors"][0]
    assert check("threads", "post", text="x" * 500 + "\n---\nHi", link=link)["errors"] == []
    assert check("threads", "post", text=link + " " + "x" * 480 + "\n---\n" + "x" * 500, link=link)["errors"] == []
    assert check("threads", "post", text="🎮" * 251)["errors"]
    notes = check("threads", "post", {"alt": {"1": "Ein Bild"}}, media=[1])["notes"]
    assert any("descriptions" in note for note in notes)


def test_the_check_counts_what_is_typed():
    text, link = "Eins #tag\n@ich\n---\nZwei\r\n#zwei", "https://example.com"
    assert final_parts(text, link) == ["Eins #tag \n@ich ", "Zwei\n#zwei \nhttps://example.com"]
    assert threads.PLATFORM.measure("post", text, link, {}) == max(length(part) for part in final_parts(text, link))
    assert final_parts(f"{link}\n---\nZwei", link) == [link, "Zwei"]
    assert final_parts("Eins\n\n\n \nZwei\n\nDrei\n---\nVier", "") == ["Eins\n\nZwei\n\nDrei", "Vier"]


async def test_problems_before_sending(make_job, samples):
    job = make_job("threads", "post", "Hallo", [samples / "wide.jpg"], browsers=site(scene="bad-file"))
    with pytest.raises(Rejected, match="could not be uploaded"):
        await publish(job)
    with pytest.raises(Rejected, match="too long"):
        await publish(make_job("threads", "post", "x" * 495, browsers=site(), link="https://example.com"))
    assert job.state["committed"] == 0


async def test_missing_file_stops_the_post(make_job, samples, monkeypatch):
    browsers = site(scene="loses-one")
    monkeypatch.setattr(threads, "ATTACH_SECONDS", 3)
    with pytest.raises(PageChanged, match="only 1 of 2"):
        await publish(make_job("threads", "post", "Hallo", [samples / "wide.jpg", samples / "tall.jpg"], browsers=browsers))
    assert not browsers.posted


async def test_unknown_topic_is_a_warning(make_job):
    result = await publish(make_job("threads", "post", "Hallo", browsers=site(scene="no-topics"), options={"topic": "Gibt es nicht"}))
    assert result.url and result.warnings == ["The topic could not be set."]


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
async def test_never_sends_by_itself(make_job, mode):
    browsers = site()
    job = make_job("threads", "post", "Hallo\n---\nZwei", mode=mode, browsers=browsers)
    with pytest.raises(StopBeforeSending) as stop:
        await publish(job)
    assert stop.value.shot and not browsers.posted and job.state["committed"] == 0
    assert bool(browsers.left_open) == (mode == "assist")


async def test_signed_out(make_job):
    with pytest.raises(NeedsLogin):
        await publish(make_job("threads", "post", "Hallo", browsers=site(scene="signed-out")))
    pages = {"https://www.threads.com/intent/post": "302:https://www.threads.com/login", "https://www.threads.com/login": "threads.html"}
    with pytest.raises(NeedsLogin):
        await publish(make_job("threads", "post", "Hallo", browsers=Site(pages)))


@pytest.mark.parametrize("topic", ["", "Gaming"])
async def test_the_picture_of_a_link_is_no_file(make_job, samples, topic):
    browsers = site(scene="preview")
    result = await publish(make_job("threads", "post", "Hallo", [samples / "wide.jpg"], browsers=browsers, link="https://example.com/a", options={"topic": topic}))
    (sent,) = browsers.sent(CREATE)
    assert result.url and not result.warnings
    assert sent["files"] == ["wide.jpg"] and sent["text"].split() == ["Hallo", "https://example.com/a"] and sent["topic"] == topic


async def test_an_upload_that_breaks_off_after_the_click(make_job, samples, monkeypatch):
    """Nothing says whether the post arrived, but the message on the page is passed on, and nobody waits half an hour for a photo."""
    monkeypatch.setattr(_meta, "QUIET", 1)
    browsers = site(scene="broken")
    with pytest.raises(RuntimeError, match="Something went wrong"):
        await publish(make_job("threads", "post", "Hallo", [samples / "wide.jpg"], browsers=browsers))
