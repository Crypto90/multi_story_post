"""Pinterest through the page for new Pins of the normal website.

The free official interface shows Pins of a new developer app only to their author until Pinterest has reviewed the app
by hand, which takes weeks. The website has no such limit.
"""

from __future__ import annotations

import re

from playwright.async_api import Error as PlaywrightError

from ..media import MediaRule
from ..web import Web, tab
from ._page import close_lists, length
from .base import Driver, Job, Option, PageChanged, Platform, PostType, Rejected, Result

WAIT = 120  # seconds for the answer to a sent Pin
LIMIT = 800
ALT = 500
PIN = re.compile(r"^https?://[^/]+/pin/(\d+)")
# Only messages that name a reason say that there is no Pin. "Your Pin could not be published" leaves it open.
CLEAR_NO = re.compile(
    r"block|spam|not allowed|invalid|\blimit|too (many|much|long|large|big)|already|duplicate|guideline|polic(y|ies)|violat|forbidden|suspended|"
    r"nicht (erlaubt|zulässig|gestattet)|gesperrt|ungültig|zu (viele|lang|groß)|bereits|richtlinie|verstößt|verboten",
    re.I,
)
UNCLEAR = re.compile(r"went wrong|unexpected|server|connection|schiefgelaufen|unerwartet|verbindung", re.I)


def final_text(text: str) -> str:
    """The text as it is typed."""
    return close_lists(text.replace("\r\n", "\n").strip())


PLATFORM = Platform(
    key="pinterest",
    name="Pinterest",
    color="#e60023",
    method="browser",
    login_url="https://www.pinterest.com/login/",
    # Not confirmed. _pinterest_sess is no use, guests get it too. If guests also get _auth, the sign-in shows as done
    # too early, and the first Pin reports that the account is signed out.
    login_cookies=(("pinterest.com", "_auth"),),
    risk="medium",
    risk_note=(
        "The rules of Pinterest bar automated access to the website without permission, so there is some risk. Keep to a few"
        " hand-picked Pins a day: many Pins with the same link count as spam."
    ),
    daily_limit=10,
    min_gap_minutes=15,
    text_length=length,
    measure=lambda _type, text, _link, _options: length(final_text(text)),  # the link has its own field
    types=(
        PostType(
            key="pin",
            label="Pin",
            leaves="a draft in the Pin editor of Pinterest",
            rule=MediaRule(min_count=1, max_count=1, max_width=2160, image_mb=20, video_mb=2000, min_seconds=4, max_seconds=300, image_format="keep"),
            max_text=LIMIT,
            alt_text="all",
            max_alt=ALT,
            options=(
                Option("board", "Board", required=True, max_length=180, help="The exact name of one of your boards."),
                Option("title", "Title", max_length=100),
            ),
            note="One image or one video. Upright pictures (2:3) are shown largest. The link opens when people click the Pin.",
        ),
    ),
)


async def publish(job: Job) -> Result:
    board = " ".join(str(job.option("board")).split())
    title = " ".join(job.title.split())
    text = final_text(job.text)
    if not board:
        raise Rejected("Pinterest needs a board")
    if length(title) > 100:
        raise Rejected("the title is too long for Pinterest (limit 100)")
    if length(text) > LIMIT:
        raise Rejected(f"the text is too long for Pinterest (limit {LIMIT})")
    warnings: list[str] = []
    async with tab(job, "https://www.pinterest.com/pin-creation-tool/") as web:
        await web.click_if("cookies")
        await _attach(web, job)
        if title:
            await web.fill("title", title)
        if text:
            await web.fill("text", text)
        if job.link:
            await web.fill("link", job.link)
            await web.page.keyboard.press("Tab")  # Publish stays disabled until this field has lost the focus
            if await web.seen("link_error", 3):
                raise Rejected(f"Pinterest does not accept the link: {' '.join(await _messages(web, 'link_error'))}")
        await _choose_board(web, board)
        if job.files[0].alt:
            await _describe(web, job.files[0].alt[:ALT], warnings)
        button = await web.enabled("send", job.patience, "upload_error")
        before = [*await _messages(web, "sent"), *await _messages(web, "problem")]
        job.commit(warnings)
        await button.click()
        return Result(await _posted(web, before, (title, board)), warnings)


async def _attach(web: Web, job: Job) -> None:
    await web.find("file", 60, visible=False)  # the editor starts long after the page itself
    await web.upload("file", [job.files[0].path])
    found = await web.first_of(["upload_error", "text"], job.patience)
    if found == "upload_error":
        raise Rejected(f"Pinterest refused the file: {' '.join(await _messages(web, 'upload_error'))}")
    await web.find("text", 5)
    await web.enabled("title", 60)


async def _choose_board(web: Web, board: str) -> None:
    await web.click("board_open")
    if await web.seen("board_search", 5):
        await web.fill("board_search", board)
    if not await web.seen("board", 10, board=board):
        if await web.seen("board_search"):
            await web.fill("board_search", "")
            await web.page.wait_for_timeout(1500)
        names = await web.locate("board_names").filter(visible=True).all_inner_texts()
        known = ", ".join(dict.fromkeys(" ".join(name.split()) for name in names if name.strip()))[:300]
        raise Rejected(f"there is no board called “{board}”" + (f". Your boards: {known}" if known else ""), hint="Create the board on Pinterest or correct its name.")
    await web.click("board", board=board)
    if not await web.gone("board", 10, board=board) or not await web.seen("board_chosen", 10, board=board):
        raise PageChanged(f"the board “{board}” could not be chosen")


async def _describe(web: Web, alt: str, warnings: list[str]) -> None:
    try:
        if not await web.seen("alt_text", 1):
            await web.click_if("more")
            await web.click_if("alt_open")
        await web.fill("alt_text", alt, 4)
    except (PageChanged, PlaywrightError):
        warnings.append("The description of the file could not be saved.")


async def _messages(web: Web, name: str) -> list[str]:
    texts = await web.locate(name).filter(visible=True).all_inner_texts()
    return [" ".join(text.split())[:300] for text in texts if text.strip()]


async def _posted(web: Web, before: list[str], own: tuple[str, ...]) -> str:
    """Wait until Pinterest confirms the Pin and return its address, if it shows one. ``own`` are words of the user, which a message may repeat."""
    message = ""
    for _ in range(WAIT * 2):
        await web.page.wait_for_timeout(500)
        try:
            if found := PIN.search(web.page.url):
                return f"https://www.pinterest.com/pin/{found[1]}/"
            if any(text not in before for text in await _messages(web, "sent")):
                if not await web.seen("sent_link", 5):
                    return ""
                return (await web.locate("sent_link").first.evaluate("e => e.href")).split("?")[0]
            for message in [text for text in await _messages(web, "problem") if text not in before]:
                reason = message
                for word in own:
                    reason = reason.replace(word, "")
                if CLEAR_NO.search(reason) and not UNCLEAR.search(reason):
                    raise Rejected(f"Pinterest answered: {message}")
        except PlaywrightError:
            continue  # the page is just changing
    raise RuntimeError(f"Pinterest did not confirm the Pin. {message}".strip())


DRIVER = Driver(PLATFORM, publish)
