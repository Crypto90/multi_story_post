"""Real, visible browsers inside the container.

Every account owns a separate Chromium profile, so several accounts of one platform stay signed in side by
side. Each running browser gets its own virtual screen, which the web interface shows live: that is how
people sign in, solve a captcha or watch a post being made.

There are two ways to run. For a human, Chromium starts like any normal program, without a debugging port;
whether the sign-in worked is read from the names in the cookie database of the profile. For publishing it
starts with a debugging port on the loopback interface of the container, and Playwright attaches to it.
Nothing here disguises the browser or solves captchas: that stays the job of the human in front of it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import socket
import sqlite3
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

from .config import Config

LOG = logging.getLogger("castwerk")
WIDTH, HEIGHT = 1360, 900
IDLE_MINUTES = 20


class BrowserError(Exception):
    pass


class BrowserBusy(BrowserError):
    pass


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


ARRIVAL = 15  # seconds until the page of the user is connected to a window that it has opened


@dataclass
class Session:
    """One running Chromium with its own screen."""

    account_id: int
    display: int
    vnc: Path
    port: int  # 0 = no debugging port, a human is using it
    processes: list[asyncio.subprocess.Process]
    touched: float = field(default_factory=time.monotonic)
    expected: float = 0  # until then somebody who has just opened the window will appear in front of it

    @property
    def alive(self) -> bool:
        return all(process.returncode is None for process in self.processes)


class Browsers:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.sessions: dict[int, Session] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._starting = asyncio.Lock()
        self._sandbox: bool | None = {"on": True, "off": False}.get(config.sandbox)
        self._playwright: Playwright | None = None
        self.viewers: dict[int, int] = {}

    # ------------------------------------------------------------ availability

    def binary(self) -> str:
        if self.config.chromium:
            return self.config.chromium
        for name in ("chromium", "chromium-browser", "google-chrome"):
            if found := shutil.which(name):
                return found
        return ""

    def available(self) -> bool:
        return bool(self.binary() and shutil.which("Xvnc"))

    @property
    def sandboxed(self) -> bool | None:
        return self._sandbox

    def lock(self, account_id: int) -> asyncio.Lock:
        return self._locks.setdefault(account_id, asyncio.Lock())

    def profile(self, account_id: int) -> Path:
        return self.config.profiles_dir / str(account_id)

    # ------------------------------------------------------------ start and stop

    async def _spawn(self, *args: str, env: dict | None = None) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            *args, env={**os.environ, **(env or {})}, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
        )

    @staticmethod
    async def _kill(process: asyncio.subprocess.Process, grace: float = 6) -> None:
        if process.returncode is not None:
            return
        try:
            # Chromium saves cookies on a clean exit, so ask politely first.
            process.send_signal(signal.SIGTERM)
            await asyncio.wait_for(process.wait(), grace)
        except TimeoutError:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
        except ProcessLookupError:
            pass

    async def _start_screen(self, display: int, vnc: Path) -> list[asyncio.subprocess.Process]:
        vnc.unlink(missing_ok=True)
        screen = await self._spawn(
            "Xvnc", f":{display}", "-geometry", f"{WIDTH}x{HEIGHT}", "-depth", "24", "-SecurityTypes", "None",
            "-rfbport", "-1", "-rfbunixpath", str(vnc), "-rfbunixmode", "0600", "-AlwaysShared", "-nolisten", "tcp",
        )
        for _ in range(100):
            if vnc.exists():
                break
            if screen.returncode is not None:
                raise BrowserError("the virtual screen did not start")
            await asyncio.sleep(0.05)
        else:
            await self._kill(screen)
            raise BrowserError("the virtual screen did not start in time")
        processes = [screen]
        if shutil.which("openbox"):  # gives popups (Google sign-in ...) a frame that can be moved and closed
            processes.append(await self._spawn("openbox", env={"DISPLAY": f":{display}"}))
        return processes

    async def _start_chromium(self, account_id: int, display: int, port: int, urls: list[str], sandbox: bool) -> asyncio.subprocess.Process | None:
        profile = self.profile(account_id)
        profile.mkdir(parents=True, exist_ok=True)
        for stale in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            (profile / stale).unlink(missing_ok=True)  # left behind when the container was recreated
        self._calm_profile(profile)
        args = [
            self.binary(), f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--password-store=basic", "--disable-dev-shm-usage", "--lang=en-US",
            "--window-position=0,0", f"--window-size={WIDTH},{HEIGHT}", "--start-maximized",
        ]
        if port:
            args += [f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1"]
        if not sandbox:
            args.append("--no-sandbox")
        process = await self._spawn(*args, *urls, env={"DISPLAY": f":{display}", "LANGUAGE": "en_US"})
        if not port:
            # Without a sandbox it is allowed to use, Chromium exits within moments.
            for _ in range(15):
                await asyncio.sleep(0.1)
                if process.returncode is not None:
                    return None
            return process
        async with httpx.AsyncClient(trust_env=False) as client:
            for _ in range(120):
                if process.returncode is not None:
                    return None
                try:
                    await client.get(f"http://127.0.0.1:{port}/json/version", timeout=1)
                    return process
                except httpx.HTTPError:
                    await asyncio.sleep(0.15)
        await self._kill(process)
        raise BrowserError("Chromium took too long to start, the computer may be busy")  # this says nothing about its sandbox

    @staticmethod
    def _calm_profile(profile: Path) -> None:
        """No 'restore pages?' bubble after a hard stop, and keep session cookies between two starts."""
        preferences = profile / "Default" / "Preferences"
        # "Continue where you left off" keeps the session cookies. Without its list of tabs it opens only our page.
        for tabs in (profile / "Default").glob("Sessions*"):
            shutil.rmtree(tabs, ignore_errors=True)
        try:
            data = json.loads(preferences.read_text()) if preferences.exists() else {}
            data.setdefault("profile", {}).update(exit_type="Normal", exited_cleanly=True, password_manager_enabled=False)
            data.setdefault("session", {})["restore_on_startup"] = 1
            data["credentials_enable_service"] = False
            data.setdefault("signin", {})["allowed"] = False  # signing in to YouTube must not turn into a Chrome profile sign-in
            preferences.parent.mkdir(parents=True, exist_ok=True)
            preferences.write_text(json.dumps(data))
        except (OSError, ValueError, AttributeError):
            pass

    async def _start(self, account_id: int, urls: list[str], debug: bool) -> Session:
        if not self.available():
            raise BrowserError("no browser is installed here, use the container image")
        async with self._starting:
            used = {session.display for session in self.sessions.values()}
            display = next(n for n in range(20, 200) if n not in used and not Path(f"/tmp/.X{n}-lock").exists())
            vnc = self.config.run_dir / f"vnc-{display}.sock"
            processes = await self._start_screen(display, vnc)
            port = _free_port() if debug else 0
            chromium = None
            try:
                if self._sandbox is not False:
                    chromium = await self._start_chromium(account_id, display, port, urls, True)
                    if chromium and self._sandbox is None:
                        self._sandbox = True
                if chromium is None and self._sandbox is not True:
                    chromium = await self._start_chromium(account_id, display, port, urls, False)
                    if chromium and self._sandbox is None:
                        self._sandbox = False
                        LOG.warning("Chromium cannot use its sandbox here. The settings page says what to do.")
                if chromium is None:
                    raise BrowserError("Chromium did not start")
            finally:
                if chromium is None:
                    for process in reversed(processes):
                        await self._kill(process, 1)
            session = Session(account_id, display, vnc, port, [*processes, chromium])
            self.sessions[account_id] = session
            return session

    async def open_for_human(self, account_id: int, url: str) -> Session:
        """Show the browser of an account to the user."""
        session = self.sessions.get(account_id)
        if session and session.alive:
            session.touched = time.monotonic()
            session.expected = session.touched + ARRIVAL
            return session
        if self.lock(account_id).locked():
            raise BrowserBusy("this account is publishing right now, try again in a moment")
        async with self.lock(account_id):
            await self.stop(account_id)
            session = await self._start(account_id, [url], debug=False)
            session.expected = time.monotonic() + ARRIVAL
            return session

    def in_use(self, account_id: int) -> bool:
        """True while a human has the window of this account open in front of them, or has opened it a moment ago."""
        session = self.sessions.get(account_id)
        return bool(session and session.alive and (self.viewers.get(account_id) or time.monotonic() < session.expected))

    def arrived(self, account_id: int) -> None:
        """From now on it counts whether somebody is there."""
        if session := self.sessions.get(account_id):
            session.expected = 0

    async def stop(self, account_id: int) -> None:
        session = self.sessions.pop(account_id, None)
        if not session:
            return
        for process in reversed(session.processes):
            await self._kill(process)
        session.vnc.unlink(missing_ok=True)

    async def stop_all(self) -> None:
        await asyncio.gather(*(self.stop(account_id) for account_id in list(self.sessions)), return_exceptions=True)
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None

    async def forget(self, account_id: int) -> None:
        """Sign out for good: remove the profile with all cookies."""
        async with self.lock(account_id):
            await self.stop(account_id)
            await asyncio.to_thread(shutil.rmtree, self.profile(account_id), True)

    async def sweep(self) -> list[int]:
        """Close browsers nobody looks at any more."""
        closed = []
        for account_id, session in list(self.sessions.items()):
            if self.viewers.get(account_id):
                session.touched = time.monotonic()
            if not session.alive or time.monotonic() - session.touched > IDLE_MINUTES * 60:
                if not self.lock(account_id).locked():
                    await self.stop(account_id)
                    closed.append(account_id)
        return closed

    # ------------------------------------------------------------ talking to Chromium

    def signed_in(self, account_id: int, wanted: tuple[tuple[str, str], ...]) -> bool:
        """Look for the login cookie of a platform in the profile. Reads names only, never values.

        Chromium writes the file with a delay of up to 30 seconds while it runs, and at once when it is closed.
        """
        default = self.profile(account_id) / "Default"
        database = next((path for path in (default / "Network" / "Cookies", default / "Cookies") if path.exists()), None)
        if database is None:
            return False
        try:
            con = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=2)
            try:
                rows = con.execute("SELECT host_key, name, expires_utc, has_expires FROM cookies").fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            return False
        now = int((time.time() + 11_644_473_600) * 1_000_000)  # Chromium counts microseconds since 1601
        for host, name, expires, has_expires in rows:
            if has_expires and expires < now:
                continue
            for domain, cookie in wanted:
                if name == cookie and (host.lstrip(".") == domain or host.endswith("." + domain)):
                    return True
        return False

    @asynccontextmanager
    async def attached(self, account_id: int, keep_open: bool = False) -> AsyncIterator[BrowserContext]:
        """Drive the browser of an account. Reuses the window the user has open, if there is one."""
        async with self.lock(account_id):
            if self.in_use(account_id):
                raise BrowserBusy("the browser window of this account is open, close it first")
            session = self.sessions.get(account_id)
            fresh = not (session and session.alive and session.port)
            if fresh:
                await self.stop(account_id)  # a window without a debugging port has to be restarted
                session = await self._start(account_id, [], debug=True)
            assert session is not None
            if self._playwright is None:
                self._playwright = await async_playwright().start()
            browser: Browser | None = None
            try:
                browser = await self._playwright.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{session.port}", timeout=30_000, is_local=True, no_defaults=True
                )
                context = browser.contexts[0]
                context.set_default_timeout(20_000)
                context.set_default_navigation_timeout(60_000)
                yield context
            finally:
                if browser:
                    try:
                        await asyncio.wait_for(browser.close(), 10)  # only detaches, Chromium keeps running
                    except Exception:
                        pass
                session.touched = time.monotonic()
                if not keep_open and not self.viewers.get(account_id):
                    await self.stop(account_id)
