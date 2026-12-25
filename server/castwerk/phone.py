"""Android bridge for the few things that exist only in the phone apps, such as Twitch and TikTok stories.

Works with anything that speaks ADB: a real phone over Wi-Fi, BlueStacks on the PC, or an emulator container.
Buttons are looked up by their text, description or id. A fixed position is only the last resort, stored as a
fraction of the screen, so it fits every resolution.
"""

from __future__ import annotations

import asyncio
import copy
import re
import secrets
import shlex
import shutil
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from .config import Config
from .db import Database

if TYPE_CHECKING:
    from .platforms.base import Job

FOLDER = "/sdcard/Pictures/Castwerk"
ADDRESS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(:\d{1,5})?$")


class PhoneError(Exception):
    """Nothing was published."""

    retry = True
    hint = "Check that the phone is on, unlocked and in the same network, then connect it again under Settings."


class Phone:
    """The phone from the settings. ``of(account)`` is the one of an account, which may have its own."""

    def __init__(self, config: Config, db: Database) -> None:
        self.config, self.db = config, db
        self.account_id = 0
        self._locks: dict[str, asyncio.Lock] = {}  # by address, two accounts can share a phone

    def of(self, account_id: int) -> Phone:
        phone = copy.copy(self)
        phone.account_id = account_id
        return phone

    # ------------------------------------------------------------ adb

    @property
    def address(self) -> str:
        return self.own_address() or self.db.setting("phone_address", "")

    def own_address(self) -> str:
        account = self.account_id and self.db.one("SELECT options FROM accounts WHERE id=?", self.account_id)
        return account["options"].get("phone") or "" if account else ""

    def _remember(self, address: str) -> None:
        if not self.account_id:
            self.db.set_setting("phone_address", address)
        elif account := self.db.one("SELECT options FROM accounts WHERE id=?", self.account_id):
            options = {key: value for key, value in account["options"].items() if key != "phone"}
            self.db.update("accounts", self.account_id, options={**options, "phone": address} if address else options)

    async def _adb(self, *args: str, timeout: float = 60, serial: str | None = None) -> bytes:
        if not shutil.which(self.config.adb):
            raise PhoneError("adb is not installed here, use the container image")
        target = ["-s", serial] if serial else []
        process = await asyncio.create_subprocess_exec(
            self.config.adb, *target, *args,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(process.communicate(), timeout)
        except TimeoutError as error:
            process.kill()
            await process.wait()
            raise PhoneError("the phone does not answer") from error
        if process.returncode:
            message = (err or out).decode(errors="replace").strip().splitlines()
            raise PhoneError(f"adb: {message[-1][:200] if message else 'failed'}")
        return out

    async def shell(self, *words: str, timeout: float = 60) -> str:
        """Run one command on the phone. Every word is quoted, so file names and texts cannot break out."""
        command = " ".join(shlex.quote(word) for word in words)
        return (await self._adb("shell", command, timeout=timeout, serial=self.address)).decode(errors="replace").strip()

    async def setup(self, address: str, pair_address: str = "", code: str = "") -> dict:
        address, pair_address = address.strip(), pair_address.strip()
        for value in filter(None, (address, pair_address)):
            if not ADDRESS.match(value):
                raise PhoneError("the address has to look like 192.168.1.20:5555")
        if not address:
            self._remember("")
            return await self.state()
        if pair_address:
            answer = (await self._adb("pair", pair_address, code, timeout=30)).decode(errors="replace")
            if "success" not in answer.lower():
                raise PhoneError(f"pairing failed: {answer.strip()[:200]}")
        if ":" not in address:
            address += ":5555"
        self._remember(address)
        await self.connect()
        return await self.state()

    async def connect(self) -> None:
        if not self.address:
            raise PhoneError("no phone is connected yet")
        answer = (await self._adb("connect", self.address, timeout=20)).decode(errors="replace")
        if "connected to" not in answer:
            raise PhoneError(f"the phone cannot be reached: {answer.strip()[:200]}")
        state = (await self._adb("get-state", timeout=20, serial=self.address)).decode().strip()
        if state != "device":
            raise PhoneError(f"the phone is {state}: confirm the question on its screen")

    async def state(self) -> dict:
        answer = {"address": self.address, "own": bool(self.own_address()), "connected": False, "model": "", "android": "", "error": ""}
        if self.address:
            try:
                await self.connect()
                answer["model"] = await self.shell("getprop", "ro.product.model")
                answer["android"] = await self.shell("getprop", "ro.build.version.release")
                answer["connected"] = True
            except PhoneError as error:
                answer["error"] = str(error)
        return answer

    # ------------------------------------------------------------ remote view

    async def picture(self) -> bytes:
        raw = await self._adb("exec-out", "screencap", "-p", timeout=20, serial=self.address)
        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-v", "error", "-f", "png_pipe", "-i", "pipe:0", "-vf", "scale=-2:960", "-q:v", "6", "-f", "mjpeg", "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await process.communicate(raw)
        if process.returncode or not out:
            raise PhoneError("the screen of the phone could not be read")
        return out

    async def size(self) -> tuple[int, int]:
        """The screen size the way it is shown right now."""
        found = re.search(r"\bcur=(\d+)x(\d+)", await self.shell("dumpsys", "window", "displays"))
        found = found or re.search(r"(\d+)x(\d+)", await self.shell("wm", "size"))
        if not found:
            raise PhoneError("the screen size could not be read")
        return int(found[1]), int(found[2])

    async def touch(self, kind: str, x: float = 0, y: float = 0, x2: float = 0, y2: float = 0, text: str = "") -> None:
        if kind in ("tap", "swipe"):
            width, height = await self.size()
            spots = [str(int(value * (edge - 1))) for value, edge in ((x, width), (y, height), (x2, width), (y2, height))]
            await self.shell("input", kind, *(spots[:2] if kind == "tap" else [*spots, "300"]))
        elif kind == "key":
            if text not in ("BACK", "HOME", "ENTER", "DEL", "APP_SWITCH", "WAKEUP"):
                raise PhoneError("this key is not allowed")
            await self.shell("input", "keyevent", f"KEYCODE_{text}")
        elif text.isascii():
            await self.shell("input", "text", text.replace(" ", "%s"))
        else:
            raise PhoneError("only plain letters can be typed from here")

    # ------------------------------------------------------------ publishing

    async def _portrait(self) -> None:
        """BlueStacks and tablets are landscape devices by nature: turn whatever it is to portrait."""
        found = re.search(r"(\d+)x(\d+)", await self.shell("wm", "size"))
        wide = bool(found) and int(found[1]) > int(found[2])
        await self.shell("settings", "put", "system", "accelerometer_rotation", "0")
        await self.shell("settings", "put", "system", "user_rotation", "1" if wide else "0")

    async def _push(self, file: Path, mime: str) -> str:
        """Copy a file to the phone and return its content:// address."""
        name = f"castwerk-{secrets.token_hex(6)}{file.suffix}"
        remote = f"{FOLDER}/{name}"
        await self.shell("mkdir", "-p", FOLDER)
        try:  # the app may still upload the last file, so only old ones go
            await self.shell("find", FOLDER, "-name", "castwerk-*", "-mtime", "+1", "-delete")
        except PhoneError:
            pass
        await self._adb("push", str(file), remote, timeout=900, serial=self.address)
        sdk = int(await self.shell("getprop", "ro.build.version.sdk") or 0)
        if sdk >= 29:
            await self.shell("content", "call", "--uri", "content://media", "--method", "scan_file", "--arg", remote)
        else:
            await self.shell("am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", f"file://{remote}")
        table = "video" if mime.startswith("video") else "images"
        for _ in range(20):
            rows = await self.shell(
                "content", "query", "--uri", f"content://media/external/{table}/media", "--projection", "_id",
                "--where", f"_display_name='{name}'",
            )
            if found := re.search(r"_id=(\d+)", rows):
                return f"content://media/external/{table}/media/{found[1]}"
            await asyncio.sleep(1)
        raise PhoneError("the phone did not add the file to its gallery")

    async def _screenshot(self, job: Job) -> str:
        name = f"{secrets.token_hex(12)}.jpg"
        try:
            (job.config.shots_dir / name).write_bytes(await self.picture())
            return name
        except (PhoneError, OSError):
            return ""

    async def _share(self, package: str, uri: str, mime: str, wanted: str) -> bool:
        """Hand the file straight to the app, if the app takes shared files. ``wanted`` is a regex for the target."""
        answer = await self.shell("cmd", "package", "query-activities", "--brief", "-a", "android.intent.action.SEND", "-t", mime, package)
        targets = [line.strip() for line in answer.splitlines() if line.strip().startswith(f"{package}/")]
        if not targets:
            return False
        component = next((target for target in targets if wanted and re.search(wanted, target, re.I)), targets[0])
        await self.shell(
            "am", "start", "-a", "android.intent.action.SEND", "-t", mime, "--eu", "android.intent.extra.STREAM", uri,
            "--grant-read-uri-permission", "-n", component,
        )
        return True

    async def publish_story(self, job: Job, app: dict):
        """Run the recipe of an app. See the selector files for the format of a recipe."""
        phone = self.of(job.account["id"])
        async with self._locks.setdefault(phone.address, asyncio.Lock()):
            try:
                return await phone._publish_story(job, app)
            finally:
                if job.mode == "rehearse" and phone.address:  # or somebody finds this story in front of the last button and presses it
                    with suppress(PhoneError):
                        await phone.shell("am", "force-stop", app["package"])
                        await phone.shell("input", "keyevent", "KEYCODE_HOME")

    async def _publish_story(self, job: Job, app: dict):
        from .platforms.base import DriverError, NeedsHuman, PageChanged, Result, StopBeforeSending

        await self.connect()
        package = app["package"]
        try:
            installed = await self.shell("pm", "path", package)
        except PhoneError:
            await self.connect()  # fails here when the phone is gone
            installed = ""  # pm ends with an error code when it does not know the app
        if not installed:
            raise NeedsHuman(f"the app {package} is not installed on the phone", hint="Install the app on the phone and sign in.")
        await self.shell("input", "keyevent", "KEYCODE_WAKEUP")
        await self.shell("wm", "dismiss-keyguard")
        await self._portrait()
        file = job.files[0]
        mime = "video/mp4" if file.kind == "video" else "image/jpeg"
        uri = await self._push(file.path, mime)
        job.log("The file is on the phone")
        for permission in ("READ_MEDIA_IMAGES", "READ_MEDIA_VIDEO", "READ_EXTERNAL_STORAGE"):
            try:
                await self.shell("pm", "grant", package, f"android.permission.{permission}")
            except PhoneError:
                pass  # depends on the Android version, the app may also ask itself
        await self.shell("am", "force-stop", package)
        shared = bool(app.get("share")) and await self._share(package, uri, mime, app.get("share_target", ""))
        if not shared:
            await self.shell("monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1")
        await asyncio.sleep(app.get("start_seconds", 8))
        if job.mode == "assist":
            stop = StopBeforeSending()
            stop.shot = await self._screenshot(job)
            raise stop
        steps = app["shared_steps"] if shared else app["steps"]
        if not any(step.get("commit") for step in steps):  # it would post for real in a rehearsal
            raise PageChanged("the recipe of this app has no step marked with “commit”", hint="Check selectors.json in the data directory.")
        try:
            doubt = await self._steps(job, steps)
        except (StopBeforeSending, PageChanged) as error:
            error.shot = await self._screenshot(job)
            raise
        shot = await self._screenshot(job)
        if doubt:  # sent or not: only a look at the phone can tell
            error = DriverError(doubt, hint="Look at the phone: is the story online?")
            error.shot = shot
            raise error
        job.log("Final screen", shot=shot)
        return Result(warnings=["Phone apps do not confirm a post, please have a look at the story once."])

    async def _steps(self, job: Job, steps: list[dict]) -> str:
        """Returns what makes it doubtful that the story was sent, or nothing."""
        from .platforms.base import PageChanged

        doubt = ""
        device = await asyncio.to_thread(self._device)
        for step in steps:
            element = await asyncio.to_thread(self._find, device, step.get("find", []), step.get("seconds", 6))
            if element is None and "at" not in step:
                if step.get("optional"):
                    continue
                raise PageChanged(f"the app does not show “{step['name']}”", hint="Look at the phone: the app may have changed or may be asking something.")
            if step.get("commit"):
                job.commit()
            if element is not None:
                await asyncio.to_thread(element.click)
            else:
                job.log(f"“{step['name']}” was not found by name, tapping its usual place", "warning")
                await self.touch("tap", *step["at"])
            await asyncio.sleep(step.get("wait", 2))
            if step.get("commit") and element is None:
                doubt = "the last button was not found by its name, so its usual place was tapped"
            elif step.get("commit") and await asyncio.to_thread(self._find, device, step["find"], 0):
                doubt = f"“{step['name']}” is still on the screen after it was pressed"
        return doubt

    def _device(self):
        try:
            import uiautomator2

            return uiautomator2.connect(self.address)
        except Exception as error:  # the library raises many unrelated types
            raise PhoneError(f"the phone cannot be controlled: {type(error).__name__}: {error}") from error

    @staticmethod
    def _find(device, names: list[str], seconds: float):
        """names: 'text=Your story', 'match=(?i)share.*', 'desc=Create' or 'id=com.app:id/button'."""
        import time

        keys = {"text": "text", "match": "textMatches", "desc": "description", "descmatch": "descriptionMatches", "id": "resourceId"}
        end = time.monotonic() + (seconds if names else 0)
        while names:
            for name in names:
                kind, _, value = name.partition("=")
                element = device(**{keys[kind]: value})
                if element.exists:
                    return element
            if time.monotonic() > end:
                return None
            time.sleep(0.5)
        return None
