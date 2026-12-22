"""Snapchat through the uploader for public profiles at profile.snapchat.com.

Snap describes the steps in its help pages, but nobody has published how the page is built. The names in
selectors/snapchat.json follow the words of the help pages and are therefore guesses. That is why this platform
starts in assist mode: Castwerk uploads the file and the user presses “Post to Snapchat”.
"""

from __future__ import annotations

import time

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator

from ..media import MediaRule
from ..web import Web, tab
from ._page import REFUSED, length, letters, messages
from .base import Driver, DriverError, Job, NeedsHuman, PageChanged, Platform, PostType, Rejected, Result, left_out

# The help page names .mp4, 5 to 60 seconds and at least 540 x 960. It names no file size, 500 MB is an assumption.
CLIP = MediaRule(
    kinds=("video",), min_count=1, min_aspect=9 / 16, max_aspect=9 / 16, target_aspect=9 / 16, max_width=1080, video_mb=500,
    min_seconds=5, max_seconds=60, still_seconds=7,
)

PLATFORM = Platform(
    key="snapchat",
    name="Snapchat",
    color="#fffc00",
    method="browser",
    login_url="https://profile.snapchat.com/",
    # From memory, no source confirms these names. The first is shared by all Snap websites after signing in.
    login_cookies=(("snapchat.com", "sc-a-session"), ("snapchat.com", "__Host-sc-a-session"), ("snapchat.com", "__Host-sc-a-auth-session")),
    risk="medium",
    risk_note=(
        "Snapchat's terms forbid programs that collect data. Whether filling in your own posts by program is fine, they do not say clearly."
        " In assist mode Castwerk only prepares the post on Snapchat's own page and you send it."
    ),
    default_mode="assist",
    daily_limit=5,
    min_gap_minutes=20,
    text_length=length,
    setup_help="You need a public profile. Accept the Creator Terms once by hand on profile.snapchat.com.",
    types=(
        PostType(
            key="story",
            label="Public story",
            rule=CLIP,
            note="Upright video of 5 to 60 seconds. A picture becomes a clip of 7 seconds. Snapchat shows no link.",
            alt_text="",
        ),
        PostType(
            key="spotlight",
            label="Spotlight",
            rule=CLIP,
            max_text=160,
            note="Upright video of 5 to 60 seconds with sound. Snapchat reviews it before it is shown, and shows neither still pictures nor links there.",
            alt_text="",
        ),
    ),
)
LABELS = {"story": "My Story", "spotlight": "Spotlight"}
WAIT = 120  # seconds for a word about the post


async def publish(job: Job) -> Result:
    other = "story" if job.post_type == "spotlight" else "spotlight"
    own = letters(job.text)
    async with tab(job, "https://profile.snapchat.com/") as web:
        await web.click_if("cookies", 2)
        await web.upload("file", [job.files[0].path], 45)
        await web.first_of(("preview", "upload_error"), 90)
        await _stop_if_refused(web)
        warnings = []
        if job.link if job.post_type == "story" else left_out(job.text, job.link):
            warnings.append("Snapchat shows no link in this post type, so it was left out.")
        if job.text and job.post_type == "spotlight":  # a story shows no text
            if await web.seen("description", 5):
                await web.fill("description", job.text)
            else:
                warnings.append("Snapchat showed no field for the description.")
        chosen = await _choose(web, job.post_type, True) and await _choose(web, other, False)
        if job.mode == "assist":
            if not chosen:
                warnings.append(f"Please choose “{LABELS[job.post_type]}” under “Send to” yourself")
            job.commit(warnings)
        if not chosen:
            raise PageChanged(f"could not choose “{LABELS[job.post_type]}” on the page", hint="Nothing was posted. Use “fill in for me” and finish the post by hand.")
        if await web.seen("terms") and not await web.locate("terms").first.is_checked():
            raise NeedsHuman("Snapchat wants you to accept its Creator Terms", hint="Open the account, read and accept them once by hand, then try again.")
        button = await _ready(web, own)
        await button.click(trial=True)
        old = letters(" ".join(await messages(web, "sent") + await messages(web, "send_error")))
        job.commit(warnings)
        await button.click()
        await _confirmed(web, own + old)
        return Result("", warnings)


async def _stop_if_refused(web: Web, own: str = "") -> None:
    if found := await messages(web, "upload_error", own):
        raise DriverError(f"Snapchat did not take the file: {found[0]}")


async def _ready(web: Web, own: str) -> Locator:
    """The upload may still fail long after the preview is there."""
    await web.find("send", 60)
    end = time.monotonic() + web.job.patience
    while True:
        await _stop_if_refused(web, own)
        try:
            button = await web.enabled("send", 5)
        except PageChanged:
            if time.monotonic() > end:
                raise
            continue
        await _stop_if_refused(web, own)
        return button


async def _confirmed(web: Web, known: str) -> None:
    """A form that is gone proves nothing, only a message does."""
    said = ""
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        if await messages(web, "sent", known):
            return
        said = said or " ".join(await messages(web, "send_error", known))
        if REFUSED.search(said):
            raise Rejected(f"Snapchat answered: {said}")
        await web.page.wait_for_timeout(500)
    raise RuntimeError("Snapchat did not confirm the post" + (f". It says: {said}" if said else ""))


async def _choose(web: Web, name: str, on: bool) -> bool:
    """Set a target under “Send to”. A missing one is fine when it has to be off."""
    if not await web.seen(name, 4 if on else 0):
        return not on
    try:
        box = web.locate(name).first
        if await box.is_checked() != on:
            await box.click()
        return await box.is_checked() == on
    except PlaywrightError:
        return False


DRIVER = Driver(PLATFORM, publish)
