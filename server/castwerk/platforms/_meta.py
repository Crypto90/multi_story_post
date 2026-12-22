"""What Instagram, Facebook and Threads have in common."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from collections.abc import Callable
from contextlib import suppress

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Request, Response

from ..web import Web
from ._page import REFUSED, close_lists
from .base import NeedsHuman, NeedsLogin, Rejected, left_out

GRACE = 6.0  # seconds between "Your post was shared" on the page and the answer that holds its address
QUIET = 30.0  # seconds to go on listening after an answer that says neither yes nor no


class Answers:
    """Listens to what the site says after the button was pressed.

    The Meta sites close their editor, or leave a dead copy of it behind, before anything reliable is visible. The
    answer to the request that creates the post is clear, and it holds the address of the new post.
    """

    def __init__(self, web: Web, wanted: Callable[[Request], bool]) -> None:
        self._web, self._wanted = web, wanted
        self._found: list[tuple[int, dict]] = []
        self._open: set[Request] = set()
        self.started = False
        self._old: dict[str, Counter] = {}

    async def start(self) -> Answers:
        """Call this directly before commit(): what the page says already is no answer to the post."""
        for name in ("posted", "post_failed"):
            self._old[name] = Counter(await self._visible(name))
        self._web.page.on("request", self._begin)
        self._web.page.on("requestfailed", self._break_off)
        self._web.page.on("response", self._read)
        return self

    @property
    def running(self) -> bool:
        """Is a request on its way that may create the post, or an answer that nobody has read yet?"""
        return bool(self._open or self._found)

    def _begin(self, request: Request) -> None:
        if request.method == "POST" and self._wanted(request):
            self._open.add(request)
            self.started = True

    def _break_off(self, request: Request) -> None:
        if request in self._open:
            self._open.discard(request)
            self._found.append((0, {}))

    async def _read(self, response: Response) -> None:
        if response.request not in self._open:
            return
        body = None
        with suppress(PlaywrightError, ValueError):
            text = (await response.text()).removeprefix("for (;;);").lstrip()
            body, _ = json.JSONDecoder().raw_decode(text)  # Facebook sends several documents in one answer
        if response.request in self._open:
            self._open.discard(response.request)
            self._found.append((response.status, body if isinstance(body, dict) else {}))

    def next(self) -> tuple[int, dict] | None:
        return self._found.pop(0) if self._found else None

    async def message(self, name: str) -> str:
        """A message that was not there before."""
        return next((Counter(await self._visible(name)) - self._old[name]).elements(), "")

    async def _visible(self, name: str) -> list[str]:
        """The page may also show the new post itself, so the words of the user are no message."""
        found = []
        with suppress(PlaywrightError):  # the page is just changing
            found = await self._web.locate(name).filter(visible=True).all_inner_texts()
        own = [_flat(self._web.job.text), *map(_flat, self._web.job.text.splitlines())]
        return [text for text in map(_flat, found) if text and not any(line.startswith(text) for line in own)]


def _flat(text: str) -> str:
    return " ".join(text.split())


async def signed_in(web: Web, *ready: str, seconds: float = 30) -> None:
    """Wait for the signed-in page. The sites show the login form under the normal address, so the URL is not enough."""
    seen = await web.first_of(["login_form", *ready], seconds)
    if re.search(str(web.table["check_url"]), web.page.url):
        raise NeedsHuman("the site wants to check your account")
    if seen == "login_form":
        raise NeedsLogin("this account is signed out")


async def close_popups(web: Web) -> None:
    """Cookie and notification questions appear at any moment, so Playwright closes them on the way."""
    popups = web.locate("popup").filter(visible=True)

    async def close() -> None:
        for _ in range(4):
            if not await popups.count():
                return
            with suppress(PlaywrightError):
                await popups.last.click(timeout=2000)  # the newest one covers the others

    await web.page.add_locator_handler(popups.first, close, no_wait_after=True)


def typed(text: str, link: str = "") -> str:
    """What the driver types and the site counts: the text, and the link if the text does not hold it."""
    text = text.replace("\r\n", "\n")
    if link := left_out(text, link):
        text = f"{text}\n{link}"
    return close_lists(text.strip())


def refuse(site: str, message: str, status: int) -> None:
    """Raise for an answer that holds no post: Rejected when it names a reason, else RuntimeError, because the post may be online."""
    message = message or {403: "not allowed", 429: "too many requests"}.get(status, "")
    if status < 500 and REFUSED.search(message):
        raise Rejected(f"{site} answered: {message[:300]}")
    if message:
        raise RuntimeError(f"{site} answered: {message[:300]}")
    raise RuntimeError(f"{site} answered with the error {status}" if status >= 400 else f"{site} did not say whether the post is online")


async def confirmed(web: Web, answers: Answers, judge: Callable[[int, dict], dict | None], site: str, seconds: float, online: bool = False) -> dict:
    """Wait until the site has decided about the post.

    Returns the created post, or {} when only the page says that it is online. ``judge`` returns the new post, or None
    while the site is still busy with it, and it raises like refuse(). An editor that closed proves nothing.
    ``online`` says that the first part of a thread is online, so commit() stays whatever happens to the next one.
    """
    now = asyncio.get_running_loop().time
    end, said, told, doubt, since, lost = now() + seconds, 0.0, "", "", 0.0, False
    questions = web.locate("question").filter(visible=True)
    while now() < end and (not doubt or answers.running or now() - since < QUIET):
        while answer := answers.next():
            try:
                if not answer[0]:
                    raise RuntimeError(f"the connection to {site} broke off")
                if (post := judge(*answer)) is not None:
                    return post
                since = now()  # the site is still busy with it, so the page will ask again
            except (Rejected, NeedsHuman, NeedsLogin) as error:
                if lost:  # the page asked again by itself, and the request before this one may have arrived
                    raise RuntimeError(str(error)) from error
                if not online and not isinstance(error, Rejected):
                    web.job.uncommit()
                raise
            except RuntimeError as error:
                doubt, since, lost = str(error), now(), True
        if told and not doubt and not answers.running:  # shown since the last round, and the server did not say it better
            if REFUSED.search(told):
                raise Rejected(f"{site} answered: {told}")
            doubt, since = f"{site} answered: {told}", now()
        told = told or (await answers.message("post_failed"))[:300]
        said = said or (now() if await answers.message("posted") else 0.0)
        if not (answers.started or told or doubt or said):  # a question like “Add a button to your post?” holds everything up
            with suppress(PlaywrightError):
                if await questions.count():
                    await questions.last.click(timeout=2000)
        if said and now() - said > GRACE and not answers.running:
            return {}
        await web.page.wait_for_timeout(500)
    if said:
        return {}
    raise RuntimeError(doubt or f"{site} did not confirm the post")


def created_media(site: str, status: int, body: dict) -> dict | None:
    """Judge an answer of /api/v1/media/configure…, which Instagram and Threads share."""
    if isinstance(body.get("payload"), dict):
        body = body["payload"]
    media = body.get("media")
    if status < 400 and isinstance(media, dict) and (media.get("code") or media.get("pk") or media.get("id")):
        return media
    message = str(body.get("message") or "")
    if status == 202 or body.get("statusCode") == 202 or "transcode not finished" in message.lower():
        return None  # the video is still being processed, the page asks again by itself
    if re.search("challenge_required|checkpoint_required", message):
        raise NeedsHuman(f"{site} wants to check your account")
    if "login_required" in message:
        raise NeedsLogin("this account is signed out")
    told = str(body.get("feedback_message") or message or body.get("errorDescription") or body.get("errorSummary") or "")
    if "feedback_required" in message:  # the name of the block that follows too many posts
        raise Rejected(f"{site} answered: {told[:300]}")
    refuse(site, told, status)
