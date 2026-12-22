import json
import re
import time
from contextlib import asynccontextmanager

import pytest
from meta_site import Site

from castwerk import phone as phone_module
from castwerk.compose import check_target
from castwerk.db import Database
from castwerk.phone import Phone
from castwerk.platforms import tiktok
from castwerk.platforms.base import DriverError, NeedsLogin, PageChanged, Rejected, Result, StopBeforeSending
from castwerk.platforms.tiktok import PLATFORM, length, publish

PAGES = {"https://www.tiktok.com/tiktokstudio/": "tiktok.html", "https://www.tiktok.com/pressed": "tiktok.html"}
CREATE = "/tiktok/web/project/post/"


class Studio(Site):
    def __init__(self, pages=PAGES, answer=None, scene="") -> None:
        super().__init__(pages, {CREATE: [(200, answer or {"status_code": 0, "status_msg": ""})]}, scene, ".tiktok.com")

    @asynccontextmanager
    async def attached(self, account_id: int, keep_open: bool = False):
        async with super().attached(account_id, keep_open) as context:
            await context.route(re.compile(CREATE), self._answer)
            yield context


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(tiktok, "SUGGESTION_SECONDS", 1)
    monkeypatch.setattr(tiktok, "WAIT", 6)


def sent(browsers):
    return browsers.sent(CREATE)


def pressed(browsers):
    return any("/pressed" in r for r in browsers.requests)


def test_length():
    assert length("Hallo") == 5
    assert length("🎮") == 2


async def test_video(make_job, samples):
    browsers = Studio()
    text = "Heute live 🎮\n#gaming #neuertag_42 und #unbekannt\nBis gleich!"
    job = make_job("tiktok", "video", text, [samples / "tall.mp4"], browsers=browsers)
    result = await publish(job)
    assert re.fullmatch(r"https://www\.tiktok\.com/@tester/video/\d{19}", result.url) and not result.warnings
    assert job.state["committed"] == 1
    [body] = sent(browsers)
    assert body["uploaded"] and body["files"] == 1 and not body["photos"]
    assert body["linked"] == ["#gaming", "#neuertag_42"]
    assert [re.sub(r"\s+", " ", line).strip() for line in body["text"].split("\n") if line.strip()] == text.split("\n")
    assert (body["audience"], body["comments"], body["reuse"], body["ai"]) == ("Everyone", True, True, False)
    assert any("#unbekannt" in line for line in job.lines)


async def test_every_option(make_job, samples):
    browsers = Studio()
    options = {"visibility": "private", "comments": False, "reuse": False, "ai": True}
    job = make_job("tiktok", "video", "Nur für mich", [samples / "wide.mp4"], options=options, link="https://example.com/#top", browsers=browsers)
    result = await publish(job)
    [body] = sent(browsers)
    assert (body["audience"], body["comments"], body["reuse"], body["ai"]) == ("Only you", False, False, True)
    assert body["text"].split() == ["Nur", "für", "mich", "https://example.com/#top"]
    assert result.warnings == []


async def test_file_name_never_becomes_the_text(make_job, samples):
    browsers = Studio()
    await publish(make_job("tiktok", "video", "", [samples / "tall.mp4"], browsers=browsers))
    assert sent(browsers)[0]["text"].strip() == ""


async def test_wrong_suggestion_does_not_change_the_text(make_job, samples):
    browsers = Studio()
    job = make_job("tiktok", "video", "Hallo #gam\nZeile zwei", [samples / "tall.mp4"], browsers=browsers)
    await publish(job)
    [body] = sent(browsers)
    assert body["text"].split() == ["Hallo", "#gam", "Zeile", "zwei"] and body["linked"] == []


async def test_photos(make_job, samples):
    browsers = Studio()
    job = make_job(
        "tiktok", "photos", "Drei Bilder #live", [samples / "tall.jpg", samples / "wide.jpg", samples / "square.png"],
        title="Mein Setup", options={"visibility": "friends"}, browsers=browsers,
    )
    result = await publish(job)
    assert "/@tester/photo/" in result.url and job.state["committed"] == 1
    [body] = sent(browsers)
    assert body["photos"] and body["files"] == 3 and body["title"] == "Mein Setup"
    assert body["linked"] == ["#live"] and body["audience"] == "Friends"


async def test_a_clear_no(make_job, samples):
    browsers = Studio()
    job = make_job("tiktok", "video", "LIMIT", [samples / "tall.mp4"], browsers=browsers)
    with pytest.raises(Rejected, match="reached the daily limit"):
        await publish(job)
    assert job.state["committed"] == 1 and not sent(browsers)


async def test_the_answer_of_the_server_says_why(make_job, samples):
    browsers = Studio(answer={"status_code": 7, "status_msg": "You are posting too fast. Take a rest."})
    with pytest.raises(Rejected, match="too fast"):
        await publish(make_job("tiktok", "video", "Hallo", [samples / "tall.mp4"], browsers=browsers))


@pytest.mark.parametrize(("text", "answer", "message"), [
    ("REFUSE", None, "Something went wrong"), ("Hallo", {"status_code": 5, "status_msg": "invalid parameters"}, "invalid parameters"),
    ("New video published on my channel!", {"status_code": 5}, "did not confirm"),
])
async def test_a_general_error_leaves_it_open(make_job, samples, text, answer, message):
    job = make_job("tiktok", "video", text, [samples / "tall.mp4"], browsers=Studio(answer=answer))
    with pytest.raises(RuntimeError, match=message):
        await publish(job)
    assert job.state["committed"] == 1


@pytest.mark.parametrize("text", ["Sorry I couldn't post yesterday\nSomething went wrong", "I couldn't upload yesterday, upload failed"])
async def test_words_of_the_user_are_no_message(make_job, samples, text):
    """They are in the editor and once more in the preview."""
    browsers = Studio()
    result = await publish(make_job("tiktok", "video", text, [samples / "tall.mp4"], browsers=browsers))
    assert result.url and len(sent(browsers)) == 1


@pytest.mark.parametrize("text", ["STAY", "SLOW"])
async def test_the_answer_confirms_and_nothing_is_sent_twice(make_job, samples, text):
    browsers = Studio()
    result = await publish(make_job("tiktok", "video", text, [samples / "tall.mp4"], browsers=browsers))
    assert result.url and len(sent(browsers)) == 1


@pytest.mark.parametrize("clear", [True, False])
async def test_a_post_that_is_not_in_the_list(make_job, samples, clear):
    """That TikTok moves on to the list is not enough, a good answer of the server is."""
    job = make_job("tiktok", "video", "HIDDEN SLOW", [samples / "tall.mp4"], browsers=Studio(answer={"status_code": 0 if clear else ""}))
    if clear:
        assert "list of your posts" in (await publish(job)).warnings[0]
    else:
        with pytest.raises(RuntimeError, match="does not show the new one"):
            await publish(job)
    assert job.state["committed"] == 1


@pytest.mark.parametrize(("option", "names"), [("comments", ["comments_box"]), ("reuse", ["reuse_box", "duet_box"])])
async def test_never_more_open_than_asked(make_job, samples, config, option, names):
    config.data_dir.mkdir(exist_ok=True)
    (config.data_dir / "selectors.json").write_text(json.dumps({"tiktok": dict.fromkeys(names, "#moved-away")}))
    browsers = Studio()
    job = make_job("tiktok", "video", "Hallo", [samples / "tall.mp4"], options={option: False}, browsers=browsers)
    with pytest.raises(PageChanged, match="switched off"):
        await publish(job)
    assert job.state["committed"] == 0 and not sent(browsers)


async def test_the_editor_counts_the_link(make_job, samples, config):
    link = "https://example.com"
    assert PLATFORM.measure("video", "🎮" * 1000, link, {}) == 2000 + 1 + len(link)
    db = Database(config.db_path)
    account = {"id": 1, "platform": "tiktok", "label": "Me", "status": "connected", "options": {}}
    post = {"title": "", "text": "x" * 2190, "link": link, "media": []}
    assert any("such as the link, is 10 characters too long" in error for error in check_target(db, post, account, "video", {})["errors"])
    db.close()
    browsers = Studio()
    with pytest.raises(Rejected, match="too long for TikTok"):
        await publish(make_job("tiktok", "video", "x" * 2190, [samples / "tall.mp4"], link=link, browsers=browsers))
    assert not browsers.requests


@pytest.mark.parametrize(("name", "kind"), [("toolong.mp4", Rejected), ("broken.mp4", DriverError)])
async def test_file_refused(make_job, samples, tmp_path, name, kind):
    file = tmp_path / name
    file.write_bytes((samples / "tall.mp4").read_bytes())
    job = make_job("tiktok", "video", "Hallo", [file], browsers=Studio())
    with pytest.raises(DriverError, match="did not take the file") as error:
        await publish(job)
    assert type(error.value) is kind and job.state["committed"] == 0


async def test_never_public_by_accident(make_job, samples, config):
    config.data_dir.mkdir(exist_ok=True)
    (config.data_dir / "selectors.json").write_text(json.dumps({"tiktok": {"audience": "#moved-away"}}))
    browsers = Studio()
    job = make_job("tiktok", "video", "Geheim", [samples / "tall.mp4"], options={"visibility": "private"}, browsers=browsers)
    with pytest.raises(PageChanged, match="who may see"):
        await publish(job)
    assert job.state["committed"] == 0 and not sent(browsers)


@pytest.mark.parametrize("mode", ["assist", "rehearse"])
@pytest.mark.parametrize(("post_type", "name"), [("video", "tall.mp4"), ("photos", "tall.jpg")])
async def test_never_sends_by_itself(make_job, samples, mode, post_type, name):
    browsers = Studio()
    job = make_job("tiktok", post_type, "Hallo", [samples / name], mode=mode, browsers=browsers)
    with pytest.raises(StopBeforeSending) as stop:
        await publish(job)
    assert stop.value.shot and not pressed(browsers) and job.state["committed"] == 0
    assert bool(browsers.left_open) == (mode == "assist")


async def test_signed_out(make_job, samples):
    pages = {"https://www.tiktok.com/tiktokstudio/": "302:https://www.tiktok.com/login?lang=en", "https://www.tiktok.com/login": "tiktok.html"}
    with pytest.raises(NeedsLogin):
        await publish(make_job("tiktok", "video", "Hallo", [samples / "tall.mp4"], browsers=Studio(pages)))


# ---------------------------------------------------------------- story


class FakeApp:
    """The TikTok app: knows its buttons by name, everything else is only a place on the screen."""

    def __init__(self, *names: str) -> None:
        self.names, self.clicked = names, []

    def __call__(self, **wanted):
        [(key, value)] = wanted.items()
        hit = next((n for n in self.names if (re.fullmatch(value, n) if key.endswith("Matches") else value == n)), None)
        app = self

        class Element:
            exists = hit is not None

            def click(self):
                app.clicked.append(hit)
                app.names = [name for name in app.names if name != hit]  # the app moves on to the next page

        return Element()


@pytest.fixture
def phone(config, tmp_path, monkeypatch):
    """The real recipe runner with a fake phone below it."""
    config.data_dir.mkdir(exist_ok=True)
    phone = Phone(config, Database(tmp_path / "phone.db"))
    phone.app, phone.taps, phone.commands = FakeApp("Profil", "Deine Story"), [], []

    async def shell(*words, timeout=60):
        phone.commands.append(words)
        return "com.zhiliaoapp.musically/.share.SystemShareActivity" if "query-activities" in words else "ok"

    async def nothing(*_args, **_more):
        return ""

    async def touch(_kind, x=0, y=0, **_more):
        phone.taps.append((x, y))

    async def sleep(_seconds):
        return None

    for name in ("connect", "_portrait", "_push", "_screenshot"):
        monkeypatch.setattr(phone, name, nothing)
    monkeypatch.setattr(phone, "shell", shell)
    monkeypatch.setattr(phone, "touch", touch)
    monkeypatch.setattr(phone, "_device", lambda: phone.app)
    monkeypatch.setattr(phone_module.asyncio, "sleep", sleep)
    monkeypatch.setattr(phone, "_find", lambda device, names, _seconds: Phone._find(device, names, 0))
    return phone


@pytest.mark.parametrize(("name", "taps"), [("tall.jpg", 5), ("tall.mp4", 2)])
async def test_story_alone(make_job, samples, phone, name, taps):
    job = make_job("tiktok", "story", files=[samples / name], phone=phone)
    result = await publish(job)
    assert isinstance(result, Result) and job.state["committed"] == 1
    assert phone.app.clicked == ["Profil", "Deine Story"]
    assert len(phone.taps) == taps and phone.taps[:2] == [(0.551, 0.146), (0.111, 0.312)]  # pictures also lose the automatic music
    assert not any("android.intent.action.SEND" in words for words in phone.commands)


async def test_story_with_unknown_language_uses_the_known_places(make_job, samples, phone):
    phone.app = FakeApp()
    job = make_job("tiktok", "story", files=[samples / "tall.mp4"], phone=phone)
    with pytest.raises(DriverError, match="usual place"):  # nobody knows what the last tap hit, so the user has to look
        await publish(job)
    assert phone.taps[0] == (0.903, 0.982) and phone.taps[-1] == (0.528, 0.978) and job.state["committed"] == 1


async def test_story_assist_only_opens_the_file(make_job, samples, phone):
    job = make_job("tiktok", "story", files=[samples / "tall.jpg"], phone=phone, mode="assist")
    with pytest.raises(StopBeforeSending):
        await publish(job)
    assert any("android.intent.action.SEND" in words for words in phone.commands)
    assert not phone.taps and not phone.app.clicked and job.state["committed"] == 0


async def test_story_rehearsal_stops_before_the_last_button(make_job, samples, phone):
    job = make_job("tiktok", "story", files=[samples / "tall.jpg"], phone=phone, mode="rehearse")
    with pytest.raises(StopBeforeSending):
        await publish(job)
    assert phone.app.clicked == ["Profil"] and job.state["committed"] == 0


def test_catalogue():
    story = PLATFORM.type("story").public(PLATFORM.method, PLATFORM.default_mode)
    assert story["method"] == "phone" and story["default_mode"] == "assist"
    assert PLATFORM.type("video").public(PLATFORM.method, PLATFORM.default_mode)["default_mode"] == "auto"
    assert all(kind["alt_text"] == "" for kind in PLATFORM.public()["types"])


async def test_an_earlier_post_is_not_taken_for_the_new_one(make_job, samples):
    result = await publish(make_job("tiktok", "video", "Hallo", [samples / "tall.mp4"], browsers=Studio(scene="earlier")))
    assert time.time() - (int(result.url.rsplit("/", 1)[1]) >> 32) < 50 and not result.warnings
    unclear = Studio(answer={"status_code": ""}, scene="earlier")
    with pytest.raises(RuntimeError, match="does not show the new one"):
        await publish(make_job("tiktok", "video", "HIDDEN", [samples / "tall.mp4"], browsers=unclear))


async def test_punctuation_behind_a_hashtag(make_job, samples):
    browsers = Studio()
    text = "Wir spielen #gaming, dann #live. #gaming🎮 #live"
    await publish(make_job("tiktok", "video", text, [samples / "tall.mp4"], browsers=browsers))
    [body] = sent(browsers)
    assert body["text"].strip() == text and body["linked"] == ["#gaming", "#live", "#gaming", "#live"]
    assert tiktok.TAG.split("Mein #हिन्दी und #️⃣") == ["Mein ", "#हिन्दी", " und #️⃣"]


async def test_hashtags_in_a_text_from_right_to_left(make_job, samples):
    browsers = Studio()
    text = "مرحبا #live، كيف الحال #gaming"
    await publish(make_job("tiktok", "video", text, [samples / "tall.mp4"], browsers=browsers))
    [body] = sent(browsers)
    assert body["text"].split() == ["مرحبا", "#live", "،", "كيف", "الحال", "#gaming"] and body["linked"] == ["#live", "#gaming"]
