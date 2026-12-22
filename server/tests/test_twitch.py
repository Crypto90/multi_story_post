import asyncio
import json
import re

import pytest

from castwerk.phone import Phone
from castwerk.platforms import twitch
from castwerk.platforms.base import DriverError, NeedsHuman, Rejected, StopBeforeSending
from castwerk.selector_table import FILES

RECIPE = json.loads((FILES / "twitch.json").read_text())["story_app"]
ENGLISH = {
    "home": {"Create": "menu"},
    "menu": {"Create a story": "question"},
    "question": {"id:com.android.permissioncontroller:id/permission_allow_foreground_only_button": "camera"},
    "camera": {"Open gallery": "gallery"},
    "gallery": {"id:com.google.android.providers.media.module:id/icon_thumbnail": "editor"},
    "editor": {"Share story": "sent"},
}
GERMAN = {
    "home": {"Nicht jetzt": "start"},
    "start": {"Erstellen": "menu"},
    "menu": {"Story": "camera"},
    "camera": {"Galerie": "gallery"},
    "gallery": {"Foto aufgenommen am 22.12.2026": "trim"},
    "trim": {"Weiter": "editor"},
    "editor": {"Story teilen": "sent"},
}


class Element:
    def __init__(self, device, label):
        self.device, self.label, self.exists = device, label, label is not None

    def click(self):
        self.device.clicks.append(self.label)
        self.device.screen = self.device.screens[self.device.screen][self.label]


class Device:
    """The Twitch app: every screen offers a few buttons, and each leads to the next screen."""

    def __init__(self, screens: dict) -> None:
        self.screens, self.screen, self.clicks = screens, "home", []

    def __call__(self, **wanted) -> Element:
        (kind, value), = wanted.items()
        for label in self.screens.get(self.screen, {}):
            name = label.removeprefix("id:")
            if (kind == "resourceId") == label.startswith("id:") and (re.fullmatch(value, name) if kind.endswith("Matches") else value == name):
                return Element(self, label)
        return Element(self, None)


class FakePhone(Phone):
    """The real phone bridge without a phone: adb answers from a table."""

    def __init__(self, config, screens: dict, installed: bool = True) -> None:
        super().__init__(config, None)
        self.device, self.installed, self.commands = Device(screens), installed, []

    address = "192.168.1.20:5555"

    async def _adb(self, *args, timeout=60, serial=None):
        line = " ".join(args)
        self.commands.append(line)
        answers = {
            "connect": "connected to phone", "get-state": "device", "pm path": "package:/data/app" if self.installed else "", "getprop ro.build.version.sdk": "34",
            "content query": "Row: 0 _id=77", "wm size": "Physical size: 1080x1920", "dumpsys window": "cur=1080x1920",
        }
        return next((answer for start, answer in answers.items() if line.removeprefix("shell ").startswith(start)), "").encode()

    def _device(self):
        return self.device


@pytest.fixture
def phone(config, monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _seconds: real(0))
    quick = {**RECIPE, "steps": [{**step, "seconds": -1} for step in RECIPE["steps"]]}
    monkeypatch.setattr(twitch, "selectors", lambda _config, _platform: {"story_app": quick})
    return lambda screens, **more: FakePhone(config, screens, **more)


@pytest.mark.parametrize("screens", [ENGLISH, GERMAN])
@pytest.mark.parametrize("name, mime", [("tall.jpg", "image/jpeg"), ("tall.mp4", "video/mp4")])
async def test_story(make_job, samples, phone, screens, name, mime):
    bridge = phone(screens)
    job = make_job("twitch", "story", "", [samples / name], phone=bridge)
    result = await twitch.publish(job)
    assert bridge.device.screen == "sent" and job.state["committed"] == 1 and result.warnings
    assert any(line.startswith("push ") for line in bridge.commands) and any("monkey -p tv.twitch.android.app" in line for line in bridge.commands)
    assert not any("input tap" in line for line in bridge.commands), "a button was not found by its name"


async def test_usual_places_when_nothing_has_a_name(make_job, samples, phone):
    bridge = phone({})
    job = make_job("twitch", "story", "", [samples / "tall.jpg"], phone=bridge)
    with pytest.raises(DriverError, match="usual place was tapped") as caught:  # after the commit, so the user is asked to look
        await twitch.publish(job)
    assert not isinstance(caught.value, Rejected)
    taps = [tuple(map(int, line.split()[-2:])) for line in bridge.commands if "input tap" in line]
    places = [(540, 1878), (540, 1600), (1030, 90), (70, 1150), (500, 1870)]  # as in legacy/upload_twitch.py
    assert len(taps) == 5 and all(abs(x - a) <= 2 and abs(y - b) <= 2 for (x, y), (a, b) in zip(taps, places, strict=True))
    assert job.state["committed"] == 1


async def test_rehearsal_stops_before_the_button(make_job, samples, phone):
    bridge = phone(ENGLISH)
    job = make_job("twitch", "story", "", [samples / "tall.jpg"], mode="rehearse", phone=bridge)
    with pytest.raises(StopBeforeSending):
        await twitch.publish(job)
    assert bridge.device.screen == "editor" and job.state["committed"] == 0


async def test_assist_only_opens_the_app(make_job, samples, phone):
    bridge = phone(ENGLISH)
    job = make_job("twitch", "story", "", [samples / "tall.jpg"], mode="assist", phone=bridge)
    with pytest.raises(StopBeforeSending):
        await twitch.publish(job)
    assert not bridge.device.clicks and job.state["committed"] == 0 and any(line.startswith("push ") for line in bridge.commands)


async def test_app_is_missing(make_job, samples, phone):
    with pytest.raises(NeedsHuman, match="not installed"):
        await twitch.publish(make_job("twitch", "story", "", [samples / "tall.jpg"], phone=phone(ENGLISH, installed=False)))


def test_catalogue():
    platform = twitch.PLATFORM
    assert platform.method == "phone" and platform.default_mode == "assist" and platform.type("story").rule.max_seconds == 60
    assert platform.type("story").alt_text == "" and platform.type("story").max_text == 0
    assert [step["name"] for step in RECIPE["steps"] if step.get("commit")] == [RECIPE["steps"][-1]["name"]]
