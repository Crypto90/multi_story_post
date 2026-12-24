"""Toolkit for the browser drivers: find things robustly, upload big files, fail with a screenshot."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager, suppress

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from .platforms.base import (
    DriverError,
    Job,
    NeedsHuman,
    NeedsLogin,
    PageChanged,
    Rejected,
    StopBeforeSending,
)
from .selector_table import selectors

HUMAN_CHECK = re.compile(
    r"captcha|verify (that )?(you are|you're|it's you)|are you (a )?human|unusual (activity|login)|suspicious|"
    r"security check|confirm (it's you|your identity)|blocked by network security|checkpoint",
    re.I,
)

# What a site says about a file that did not arrive. “Your video hasn't finished uploading yet” or “This post can't be boosted” is none of it.
FILE_FAILED = re.compile(
    r"\b(could ?n.t|could not|can.t|can ?not|failed to|unable to|did ?n.t|did not) (be )?(upload|process|add|read|open|load|import)|"
    r"\bfail(ed|ure)\b|not (support|allowed)|at least|\b(skipped|removed|damaged|corrupt)|mindestens|beschädigt|übersprungen|"
    r"n.t support|unsupported|too (long|short|large|big|small)\b|exceed|went wrong|try again|upload error|"
    r"(?<!noch )nicht (hochgeladen|hochladen|verarbeitet|verarbeiten|hinzugefügt|geladen|gelesen|geöffnet|unterstützt)|"
    r"fehler beim|fehlgeschlagen|schiefgelaufen|abgebrochen|erneut|zu (lang|kurz|groß|klein)\b",
    re.I,
)
# The file itself is the problem, so sending it again cannot help.
BAD_FILE = re.compile(
    r"too (long|short|large|big|small)|\b(un)?supported\b|n.t support|not support|\bformat|at least|exceed|zu (lang|kurz|groß|klein)|unterstützt|mindestens",
    re.I,
)


async def screenshot(page: Page, job: Job) -> str:
    """Save what the page looks like now. Never let a broken screenshot hide the real problem."""
    name = f"{secrets.token_hex(12)}.jpg"
    try:
        await page.screenshot(path=job.config.shots_dir / name, type="jpeg", quality=70, timeout=10_000)
        return name
    except Exception:
        return ""


@asynccontextmanager
async def tab(job: Job, url: str) -> AsyncIterator[Web]:
    """Open a page in the browser of the account, and attach a screenshot to whatever goes wrong."""
    async with job.browsers.attached(job.account["id"], keep_open=job.mode == "assist") as context:
        page = await context.new_page()
        page.on("dialog", lambda dialog: asyncio.ensure_future(dialog.accept()))  # "leave this page?"
        web = Web(page, job)
        keep = False
        try:
            await web.goto(url)
            yield web
        except StopBeforeSending as stop:
            stop.shot = await screenshot(page, job)
            keep = job.mode == "assist"
            if keep:
                # Leave exactly one tab behind: the one the user has to finish.
                for other in context.pages:
                    if other is not page:
                        await other.close()
                await page.bring_to_front()
            raise
        except PlaywrightTimeout as error:
            wrapped = PageChanged(
                "the page did not react as expected: " + _first_line(error),
                hint="Open the account to see what it shows. The site may have changed or may be asking something.",
            )
            wrapped.shot = await screenshot(page, job)
            await web.explain(wrapped)
            raise wrapped from error
        except PlaywrightError as error:
            wrapped = RuntimeError(_first_line(error)) if job.mode == "auto" else DriverError(_first_line(error))
            wrapped.shot = await screenshot(page, job)
            raise wrapped from error
        except Exception as error:
            if not getattr(error, "shot", ""):
                error.shot = await screenshot(page, job)
            raise
        finally:
            if not keep:
                try:
                    await page.close()
                except PlaywrightError:
                    pass


def _first_line(error: Exception) -> str:
    return (str(error).strip().splitlines() or [type(error).__name__])[0][:300]


class Web:
    """One page plus the selectors of its platform. ``names`` are keys in selectors.json."""

    def __init__(self, page: Page, job: Job) -> None:
        self.page = page
        self.job = job
        self.table = selectors(job.config, job.account["platform"])

    # ------------------------------------------------------------ finding

    def css(self, name: str) -> list[str]:
        found = self.table.get(name)
        if not found:
            raise KeyError(f"no selector called {name} for {self.job.account['platform']}")
        return [found] if isinstance(found, str) else list(found)

    def locate(self, name: str, root: Page | Locator | None = None, **values: str) -> Locator:
        """All alternatives of a selector as one locator. ``{x}`` in a selector is replaced by values['x']."""
        root = root or self.page
        combined: Locator | None = None
        for selector in self.css(name):
            for key, value in values.items():
                selector = selector.replace("{" + key + "}", value.replace("\\", "\\\\").replace('"', '\\"'))
            locator = root.locator(selector)
            combined = locator if combined is None else combined.or_(locator)
        assert combined is not None
        return combined

    async def seen(self, name: str, seconds: float = 0, **values: str) -> bool:
        try:
            await self.locate(name, **values).filter(visible=True).first.wait_for(state="visible", timeout=max(seconds, 0.05) * 1000)
            return True
        except PlaywrightTimeout:
            return False

    async def find(self, name: str, seconds: float = 20, visible: bool = True, **values: str) -> Locator:
        locator = self.locate(name, **values)
        if visible:
            locator = locator.filter(visible=True)
        try:
            await locator.first.wait_for(state="visible" if visible else "attached", timeout=seconds * 1000)
        except PlaywrightTimeout:
            error = PageChanged(
                f"could not find “{name.replace('_', ' ')}” on the page",
                hint="Open the account to see what the page shows. If the site was redesigned, its selectors need an update.",
            )
            error.shot = await screenshot(self.page, self.job)
            await self.explain(error)
            raise error from None
        return locator.first

    async def explain(self, error: Exception) -> None:
        """Turn 'button missing' into 'signed out' or 'captcha' when that is what happened."""
        shot = getattr(error, "shot", "")
        better: DriverError | None = None
        if self.table.get("signed_out_url") and re.search(str(self.table["signed_out_url"]), self.page.url):
            better = NeedsLogin("this account is signed out")
        else:
            try:
                text = await self.page.locator("body").inner_text(timeout=3000)
                for typed in await self.page.locator("[contenteditable]:not([contenteditable=false])").all_inner_texts():
                    text = text.replace(typed.strip() or "\0", "")  # the user may write about captchas
            except PlaywrightError:
                text = ""
            if len(text) < 6000 and HUMAN_CHECK.search(text):
                better = NeedsHuman("the site wants to check that you are human")
        if better:
            better.shot = shot
            raise better from error

    # ------------------------------------------------------------ doing

    async def goto(self, url: str) -> None:
        try:
            await self.page.goto(url, wait_until="domcontentloaded")
        except PlaywrightTimeout as error:
            raise DriverError("the site did not answer in time") from error
        except PlaywrightError as error:
            raise DriverError(f"the site could not be opened: {_first_line(error)}") from error
        pattern = self.table.get("signed_out_url")
        if pattern:
            await self.page.wait_for_timeout(1200)  # client-side redirects to the login page
            if re.search(str(pattern), self.page.url):
                raise NeedsLogin("this account is signed out")

    async def click(self, name: str, seconds: float = 20, **values: str) -> None:
        await (await self.find(name, seconds, **values)).click()

    async def click_if(self, name: str, seconds: float = 1.5, **values: str) -> bool:
        """For popups that only appear sometimes."""
        if not await self.seen(name, seconds, **values):
            return False
        try:
            await self.locate(name, **values).filter(visible=True).first.click(timeout=5000)
            return True
        except PlaywrightError:
            return False

    async def fill(self, name: str, text: str, seconds: float = 20, **values: str) -> None:
        """Fill an input, a textarea or a rich text editor and check that the text arrived."""
        field = await self.find(name, seconds, **values)
        editable = await field.evaluate("e => e.isContentEditable")
        if not editable:
            await field.fill(text)
            if not _whole(await field.input_value(), text):
                raise PageChanged(f"the site cuts the text in “{name.replace('_', ' ')}” off", hint="Make it shorter.")
            return
        for _ in range(3):
            await field.click()
            await self.page.keyboard.press("ControlOrMeta+a")
            await self.page.keyboard.press("Delete")
            if text:
                await self._insert(text)
            await self.page.wait_for_timeout(300)
            if _squash(await field.inner_text()) == _squash(text):
                return
        got = await field.inner_text()
        # A caption of nothing but emoji leaves no letters to compare. Then at least something has to be there.
        there = got.strip() or await field.evaluate("e => !!e.querySelector('img:not(.ProseMirror-separator)')")
        if not text or not there or not _letters(got).startswith(_letters(text)[:10]):
            raise PageChanged("the text did not arrive in the editor", hint="Open the window of this account: is something else in the editor?")
        if len(_letters(got)) > len(_letters(text)) * 1.3:
            raise PageChanged("the editor holds more than the text of this post", hint="Open the window of this account and empty the editor.")
        if not _whole(got, text):
            raise PageChanged("the editor did not take the whole text", hint="Often a sign that the text is too long for this account.")
        self.job.log("The editor changed the text slightly (often a link, an emoji or a hashtag)", "warning")

    async def _insert(self, text: str) -> None:
        lines = text.split("\n")
        for number, line in enumerate(lines):
            if number:
                await self.page.keyboard.press("Shift+Enter" if self.table.get("soft_breaks") else "Enter")
            if line:
                await self.page.keyboard.insert_text(line)

    async def upload(self, name: str, paths: Iterable, seconds: float = 30) -> None:
        """Hand local files to a file input. Chromium reads them from disk itself, whatever their size."""
        field = await self.find(name, seconds, visible=False)
        await field.set_input_files([str(path) for path in paths], timeout=120_000)

    async def gone(self, name: str, seconds: float, **values: str) -> bool:
        try:
            await self.locate(name, **values).filter(visible=True).first.wait_for(state="hidden", timeout=seconds * 1000)
            return True
        except PlaywrightTimeout:
            return False

    async def enabled(self, name: str, seconds: float, stop: str = "", **values: str) -> Locator:
        """Wait until a button can really be pressed, e.g. because an upload has finished. ``stop`` names the messages
        about files: when one of several files fails, the sites go on without it."""
        button = await self.find(name, min(seconds, 60), **values)
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while loop.time() < end:
            try:
                ready = await button.evaluate(
                    "e => !e.disabled && e.getAttribute('aria-disabled') !== 'true' && e.getAttribute('data-disabled') !== 'true'"
                    " && !e.hasAttribute('disabled')", timeout=2000,
                )
            except PlaywrightError:
                ready = False
            if stop:
                await self.stop_if_a_file_failed(stop)
            if ready:
                return button
            await self.page.wait_for_timeout(700)
        raise PageChanged(f"“{name.replace('_', ' ')}” stayed disabled", hint="The upload may be stuck, or the page wants something else first.")

    async def stop_if_a_file_failed(self, name: str) -> None:
        """Look at the messages about files. Those that only say how far an upload is do not count."""
        texts: list[str] = []
        with suppress(PlaywrightError):  # the page is just changing
            texts = await self.locate(name).filter(visible=True).all_inner_texts()
        if said := next((" ".join(text.split())[:300] for text in texts if FILE_FAILED.search(text)), ""):
            raise (Rejected if BAD_FILE.search(said) else DriverError)(f"the site did not take a file: {said}")

    async def first_of(self, names: Iterable[str], seconds: float) -> str:
        """Wait for whichever appears first and return its name, or '' when none does."""
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        names = list(names)
        while loop.time() < end:
            for name in names:
                if await self.locate(name).filter(visible=True).count():
                    return name
            await self.page.wait_for_timeout(400)
        return ""


def _letters(text: str) -> str:
    """Editors may show emoji as pictures and break lines in their own way, so only letters and digits are compared."""
    return re.sub(r"\W+", "", text)


def _whole(got: str, wanted: str) -> bool:
    """Did the text arrive from its beginning to its end, and nothing else?"""
    got, wanted = _letters(got), _letters(wanted)
    end = wanted[-15:]
    at = got.rfind(end)  # the last words may also stand further up, for example the same link
    return got.startswith(wanted[:10]) and at >= 0 and at + len(end) >= len(wanted) * 0.9 and len(got) <= len(wanted) * 1.3


def _squash(text: str) -> str:
    return re.sub(r"[\s\u200b\ufeff]+", " ", text).strip()

