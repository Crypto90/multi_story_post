"""The Android bridge against a fake adb that writes down what it is told, and a fake screen."""

import json
import re
import stat

import pytest

from castwerk.db import Database
from castwerk.phone import Phone, PhoneError
from castwerk.platforms.base import DriverError, NeedsHuman, PageChanged, StopBeforeSending

# Behaves like adb: “shell” takes one string, which the phone hands to its own sh. The answers come from a JSON file.
ADB = """#!/usr/bin/env python3
import json, pathlib, subprocess, sys
root, args = pathlib.Path(__file__).parent, sys.argv[1:]
serial = args[1] if args[:1] == ["-s"] else ""
args = args[2:] if serial else args
words = args
if args[0] == "shell":
    assert len(args) == 2, "the command has to arrive as one string"
    script = 'for word in "$@"; do printf "%s\\\\0" "$word"; done'
    words = ["shell", *subprocess.run(["sh", "-c", "set -- " + args[1] + "; " + script], capture_output=True, text=True).stdout.split("\\0")[:-1]]
with (root / "calls.jsonl").open("a") as file:
    file.write(json.dumps({"serial": serial, "words": words}) + "\\n")
line = " ".join(words)
for start, answer in json.loads((root / "answers.json").read_text()).items():
    if line.startswith(start):
        code, text = answer if isinstance(answer, list) else (0, answer)
        if start == "exec-out":
            sys.stdout.buffer.write(pathlib.Path(text).read_bytes())
        else:
            print(text)
        sys.exit(code)
"""

ANSWERS = {
    "connect": "connected to 192.168.1.20:5555", "get-state": "device", "pair": "Successfully paired to 192.168.1.20:41234",
    "shell getprop ro.product.model": "Pixel 9", "shell getprop ro.build.version.release": "16", "shell getprop ro.build.version.sdk": "36",
    "shell dumpsys window displays": "  init=1080x2400 420dpi cur=1080x2400 app=1080x2400", "shell wm size": "Physical size: 1080x2400",
    "shell pm path com.example.app": "package:/data/app/base.apk", "shell pm path": [1, ""], "shell content query": "Row: 0 _id=77",
    "shell cmd package query-activities": "2 activities found:\n  com.example.app/.Main\n  com.example.app/.share.StoryActivity\n  com.other/.X",
}


@pytest.fixture
def adb(tmp_path, config, samples):
    """The fake program. ``adb(start=answer)`` changes answers, ``adb.calls()`` returns what the phone was told."""
    folder = tmp_path / "platform tools"
    folder.mkdir()
    program = folder / "adb"
    program.write_text(ADB)
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    config.adb = str(program)

    class Adb:
        answers = {**ANSWERS, "exec-out": str(samples / "square.png")}

        def answer(self, **changes) -> None:
            self.answers = {**{key.replace("_", " "): value for key, value in changes.items()}, **self.answers}
            (folder / "answers.json").write_text(json.dumps(self.answers))

        def calls(self) -> list[str]:
            file = folder / "calls.jsonl"
            return [" ".join(json.loads(line)["words"]) for line in file.read_text().splitlines()] if file.exists() else []

        def raw(self) -> list[dict]:
            return [json.loads(line) for line in (folder / "calls.jsonl").read_text().splitlines()]

    fake = Adb()
    fake.answer()
    return fake


@pytest.fixture
def phone(config, adb):
    db = Database(config.db_path)
    db.set_setting("phone_address", "192.168.1.20:5555")
    yield Phone(config, db)
    db.close()


class Element:
    def __init__(self, screen, name: str) -> None:
        self.screen, self.name = screen, name

    @property
    def exists(self) -> bool:
        return self.name in self.screen.shown

    def click(self) -> None:
        self.screen.clicked.append(self.name)
        if not self.screen.stuck:
            self.screen.shown.discard(self.name)


class Screen:
    """Stands in for uiautomator2: finds what is shown by text or by a regular expression."""

    def __init__(self, *shown: str) -> None:
        self.shown, self.clicked, self.stuck = set(shown), [], False

    def __call__(self, text="", textMatches="", description="", descriptionMatches="", resourceId=""):
        pattern = textMatches or descriptionMatches
        if pattern:
            return Element(self, next((name for name in self.shown if re.fullmatch(pattern, name)), ""))
        return Element(self, text or description or resourceId)


APP = {
    "package": "com.example.app", "start_seconds": 0,
    "steps": [
        {"name": "Not now", "find": ["text=Not now"], "optional": True, "seconds": 0, "wait": 0},
        {"name": "Create", "find": ["desc=Create", "match=(?i)new story"], "seconds": 0, "wait": 0},
        {"name": "Gallery", "find": [], "at": [0.5, 1.0], "wait": 0},
        {"name": "Share", "find": ["id=com.example.app:id/share"], "seconds": 0, "wait": 0, "commit": True},
    ],
    "shared_steps": [{"name": "Share", "find": ["id=com.example.app:id/share"], "seconds": 0, "wait": 0, "commit": True}],
}
SHARE = "com.example.app:id/share"


@pytest.fixture
def play(phone, make_job, samples, monkeypatch):
    """Run the recipe with a given screen. Returns the job; ``screen.clicked`` holds what was pressed."""

    async def run(screen: Screen, app: dict = APP, file: str = "tall.jpg", mode: str = "auto"):
        monkeypatch.setattr(phone, "_device", lambda: screen)
        job = make_job("tiktok", "story", files=[samples / file], phone=phone, mode=mode)
        run.job = job
        return await phone.publish_story(job, app)

    return run


# ---------------------------------------------------------------- talking to the phone


@pytest.mark.parametrize("word", [
    "two words", "it's", 'say "hi"', "$(reboot)", "`reboot`", "a; reboot", "a && reboot", "a | reboot", "a > /sdcard/x", "$HOME", "\\",
    "'", "''", "*", "~", "#", "-n", "", "line\nbreak", "Grüße 🎉", "'; reboot; '", "%s",
])
async def test_no_word_breaks_out_of_the_command(phone, adb, word):
    await phone.shell("log", word, "end")
    assert adb.raw()[-1] == {"serial": "192.168.1.20:5555", "words": ["shell", "log", word, "end"]}


@pytest.mark.parametrize("address", ["192.168.1.20", "192.168.1.20:5555", " 192.168.1.20:5555 ", "phone.lan", "blue_stacks-1:5556"])
async def test_connect(phone, adb, address):
    state = await phone.setup(address)
    full = address.strip() if ":" in address else f"{address}:5555"
    assert state == {"address": full, "own": False, "connected": True, "model": "Pixel 9", "android": "16", "error": ""}
    assert adb.calls()[0] == f"connect {state['address']}"


@pytest.mark.parametrize("address", ["a b", "1.2.3.4;reboot", "-e", "--help", "$(id)", "1.2.3.4:port", "1.2.3.4:123456", "a\nb", "http://1.2.3.4", "../x", "[::1]:5555"])
@pytest.mark.parametrize("field", ["address", "pair_address"])
async def test_strange_addresses_never_reach_adb(phone, adb, address, field):
    with pytest.raises(PhoneError, match="has to look like"):
        await phone.setup(**{"address": "1.2.3.4", field: address})
    assert not adb.calls() and phone.address == "192.168.1.20:5555"


async def test_pairing(phone, adb):
    assert (await phone.setup("192.168.1.20", "192.168.1.20:41234", "123456"))["connected"]
    assert adb.calls()[:2] == ["pair 192.168.1.20:41234 123456", "connect 192.168.1.20:5555"]
    adb.answers.pop("pair")
    adb.answer(pair="Failed: Wrong password")
    with pytest.raises(PhoneError, match="Wrong password"):
        await phone.setup("192.168.1.30", "192.168.1.30:41234", "000000")
    assert phone.address == "192.168.1.20:5555"


async def test_forget_the_phone(phone, adb):
    assert await phone.setup("") == {"address": "", "own": False, "connected": False, "model": "", "android": "", "error": ""}
    assert not adb.calls()
    with pytest.raises(PhoneError, match="no phone"):
        await phone.connect()


@pytest.mark.parametrize(("answers", "words"), [
    ({"connect": "failed to connect to 192.168.1.20:5555"}, "cannot be reached"), ({"get-state": "unauthorized"}, "confirm the question"),
    ({"get-state": [1, "error: device offline"]}, "device offline"),
])
async def test_a_phone_that_is_not_ready(phone, adb, answers, words):
    adb.answers.update(answers)
    adb.answer()
    state = await phone.state()
    assert not state["connected"] and words in state["error"]


async def test_missing_adb(phone, config):
    config.adb = "adb-that-does-not-exist"
    assert "not installed" in (await phone.state())["error"]


async def test_a_phone_that_does_not_answer(phone, adb, config, tmp_path):
    slow = tmp_path / "slow"
    slow.write_text("#!/bin/sh\nexec sleep 30\n")
    slow.chmod(0o700)
    config.adb = str(slow)
    with pytest.raises(PhoneError, match="does not answer"):
        await phone.shell("ls", timeout=0.1)


# ---------------------------------------------------------------- the remote control


async def test_picture(phone, adb, tmp_path):
    assert (await phone.picture())[:2] == b"\xff\xd8"
    (tmp_path / "broken").write_text("error: no screen")
    adb.answers["exec-out"] = str(tmp_path / "broken")
    adb.answer()
    with pytest.raises(PhoneError, match="could not be read"):
        await phone.picture()


async def test_touch(phone, adb):
    await phone.touch("tap", 0.5, 0.25)
    await phone.touch("tap", 1, 1)  # the last pixel, not the one behind it
    await phone.touch("swipe", 0.5, 0.8, 0.5, 0.2)
    await phone.touch("key", text="BACK")
    await phone.touch("text", text="it's me; reboot")
    assert [call for call in adb.calls() if " input " in call] == [
        "shell input tap 539 599", "shell input tap 1079 2399", "shell input swipe 539 1919 539 479 300", "shell input keyevent KEYCODE_BACK",
        "shell input text it's%sme;%sreboot",
    ]
    for kind, text in (("key", "POWER"), ("key", "BACK; reboot"), ("text", "Grüße")):
        with pytest.raises(PhoneError):
            await phone.touch(kind, text=text)


async def test_the_size_of_a_turned_screen(phone, adb):
    adb.answers["shell dumpsys window displays"] = "init=1080x2400 cur=2400x1080"
    adb.answer()
    assert await phone.size() == (2400, 1080)
    adb.answers["shell dumpsys window displays"] = ""
    adb.answer()
    assert await phone.size() == (1080, 2400)
    adb.answers["shell wm size"] = ""
    adb.answer()
    with pytest.raises(PhoneError, match="screen size"):
        await phone.size()


# ---------------------------------------------------------------- recipes


async def test_a_story(play, adb, config):
    screen = Screen("New story", SHARE)
    result = await play(screen)
    calls = adb.calls()
    assert screen.clicked == ["New story", SHARE] and play.job.state["committed"] == 1 and "do not confirm" in result.warnings[0]
    assert "shell input tap 539 2399" in calls  # the step that only has a place
    pushed = next(call for call in calls if call.startswith("push "))
    assert re.search(r"/sdcard/Pictures/Castwerk/castwerk-[0-9a-f]{12}\.jpg$", pushed)
    assert any(call.startswith("shell content query --uri content://media/external/images/media") for call in calls)
    order = [next(n for n, call in enumerate(calls) if start in call) for start in ("push ", "force-stop com.example.app", "monkey -p com.example.app", "input tap")]
    assert order == sorted(order)
    assert len(list(config.shots_dir.iterdir())) == 1 and "usual place" in " ".join(play.job.lines)


async def test_a_blind_tap_on_the_last_button_is_not_called_a_success(play, config):
    """The button was not found by its name. Whatever is at its usual place now, nobody knows whether the story is online."""
    steps = [*APP["steps"][:-1], {**APP["steps"][-1], "at": [0.9, 0.9]}]
    with pytest.raises(DriverError, match="usual place") as error:
        await play(Screen("Create"), {**APP, "steps": steps})
    assert play.job.state["committed"] == 1 and (config.shots_dir / error.value.shot).is_file()


async def test_a_button_that_stays_is_not_called_a_success(play):
    screen = Screen("Create", SHARE)
    screen.stuck = True
    with pytest.raises(DriverError, match="still on the screen"):
        await play(screen)
    assert play.job.state["committed"] == 1


async def test_old_files_leave_the_phone(play, adb):
    adb.answer(shell_find=[1, "find: unknown option"])  # an old Android without it is no reason to stop
    await play(Screen("Create", SHARE))
    calls = adb.calls()
    assert "shell find /sdcard/Pictures/Castwerk -name castwerk-* -mtime +1 -delete" in calls


async def test_a_video_goes_to_the_video_gallery(play, adb):
    await play(Screen("Create", SHARE), file="tall.mp4")
    assert any("content://media/external/video/media" in call for call in adb.calls())


async def test_optional_steps(play):
    screen = Screen("Not now", "Create", SHARE)
    await play(screen)
    assert screen.clicked == ["Not now", "Create", SHARE]


async def test_the_app_looks_different(play, config):
    screen = Screen("Create")
    with pytest.raises(PageChanged, match="does not show “Share”") as error:
        await play(screen)
    assert play.job.state["committed"] == 0 and (config.shots_dir / error.value.shot).is_file()


async def test_rehearsal_stops_in_front_of_the_button(play, adb):
    screen = Screen("Create", SHARE)
    with pytest.raises(StopBeforeSending) as stop:
        await play(screen, mode="rehearse")
    assert screen.clicked == ["Create"] and stop.value.shot and play.job.state["committed"] == 0
    assert adb.calls()[-2:] == ["shell am force-stop com.example.app", "shell input keyevent KEYCODE_HOME"]  # nobody finds it in front of the last button
    with pytest.raises(PageChanged):
        await play(Screen(), mode="rehearse")
    assert adb.calls()[-1] == "shell input keyevent KEYCODE_HOME"


async def test_assist_only_opens_the_app(play, adb):
    screen = Screen("Create", SHARE)
    with pytest.raises(StopBeforeSending):
        await play(screen, mode="assist")
    assert not screen.clicked and "shell input keyevent KEYCODE_HOME" not in adb.calls()


async def test_a_recipe_without_the_important_mark(play):
    """The recipe can be changed by the user. Without “commit” a rehearsal would post for real."""
    steps = [{key: value for key, value in step.items() if key != "commit"} for step in APP["steps"]]
    screen = Screen("Create", SHARE)
    with pytest.raises(PageChanged, match="commit"):
        await play(screen, {**APP, "steps": steps}, mode="rehearse")
    assert not screen.clicked


async def test_sharing_goes_to_the_right_place_of_the_app(play, adb):
    screen = Screen(SHARE)
    await play(screen, {**APP, "share": True, "share_target": "story"})
    start = next(call for call in adb.calls() if "am start" in call)
    assert "-n com.example.app/.share.StoryActivity" in start and "content://media/external/images/media/77" in start and "--grant-read-uri-permission" in start
    assert screen.clicked == [SHARE] and not any("monkey" in call for call in adb.calls())


async def test_an_app_that_takes_no_files(play, adb):
    adb.answers["shell cmd package query-activities"] = "No activities found"
    adb.answer()
    screen = Screen("Create", SHARE)
    await play(screen, {**APP, "share": True})
    assert screen.clicked == ["Create", SHARE]


async def test_the_app_is_not_installed(play, adb):
    """“pm path” answers with nothing and an error code. That is not a phone that went away."""
    with pytest.raises(NeedsHuman, match="com.missing.app is not installed"):
        await play(Screen(), {**APP, "package": "com.missing.app"})
    assert not any(call.startswith("push") for call in adb.calls())


async def test_the_phone_goes_away(play, adb):
    adb.answers["shell pm path com.example.app"] = [1, "error: device offline"]
    adb.answers["get-state"] = "device"
    adb.answer()
    adb.answers["connect"] = "failed to connect"
    adb.answer()
    with pytest.raises(PhoneError) as error:
        await play(Screen("Create", SHARE))
    assert error.value.retry and play.job.state["committed"] == 0


async def test_the_gallery_never_shows_the_file(play, adb, monkeypatch):
    adb.answers["shell content query"] = "No result found."
    adb.answer()

    async def at_once(_seconds):
        return None

    monkeypatch.setattr("castwerk.phone.asyncio.sleep", at_once)
    with pytest.raises(PhoneError, match="gallery"):
        await play(Screen("Create", SHARE))


async def test_wide_devices_are_turned(play, adb):
    adb.answers["shell wm size"] = "Physical size: 1920x1080"
    adb.answer()
    await play(Screen("Create", SHARE))
    assert "shell settings put system user_rotation 1" in adb.calls()


# ---------------------------------------------------------------- several phones


@pytest.fixture
def two(phone):
    """Accounts 1 and 2. The second one gets its own phone."""
    brand = phone.db.insert("brands", name="Test", created_at="2026-12-22T12:00:00Z")
    for number in (1, 2):
        phone.db.insert("accounts", brand_id=brand, platform="twitch", label=f"Channel {number}", options={"mode": "auto"}, created_at="2026-12-22T12:00:00Z")
    return phone


async def test_an_account_can_have_its_own_phone(two):
    state = await two.of(2).setup("192.168.1.21")
    assert (state["address"], state["own"], state["connected"]) == ("192.168.1.21:5555", True, True)
    assert two.of(1).address == two.address == "192.168.1.20:5555" and not two.of(1).own_address()
    assert two.db.one("SELECT options FROM accounts WHERE id=2")["options"] == {"mode": "auto", "phone": "192.168.1.21:5555"}
    assert (await two.of(2).setup(""))["address"] == "192.168.1.20:5555"  # back to the shared one
    assert two.db.one("SELECT options FROM accounts WHERE id=2")["options"] == {"mode": "auto"}


async def test_a_story_goes_to_the_phone_of_its_account(two, adb, play):
    await two.of(1).setup("192.168.1.21:5555")
    before = len(adb.raw())
    await play(Screen("Create", SHARE))  # the job belongs to account 1
    assert {call["serial"] for call in adb.raw()[before:] if call["words"][0] != "connect"} == {"192.168.1.21:5555"}
