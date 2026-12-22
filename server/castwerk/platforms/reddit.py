"""Reddit through the normal website.

Reddit closes its free programming interface in March 2027 and gives out no new keys, so only the website is left.
Reddit wants a human behind each post, so this account type starts in assist mode.

The submit page is built from web components. Playwright looks into their open shadow roots by itself.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator

from ..media import MediaRule
from ..web import Web, tab
from ._page import length
from .base import Driver, Job, Option, PageChanged, Platform, PostType, Rejected, Result, left_out

COMMUNITY = re.compile(r"^(?:(?:https?://)?(?:\w+\.)?reddit\.com)?/?(?:(r|u|user)/)?([A-Za-z0-9_-]{2,30})/?$", re.I)
POSTED = re.compile(r"^https?://[^/]+/(?:r|u|user)/[^/]+/comments/(\w+)|[?&]created=t3_(\w+)")
# Only messages that name a reason say that there is no post. "Something went wrong, try again" leaves it open.
CLEAR_NO = re.compile(
    r"too much|doing that a lot|try again in \d|(not|n.t) (be )?allow|required|must |banned|invalid|too (long|short|large|big)|already been|duplicate|\blimit|"
    r"\brules?\b|flair|karma|permission|automod|blocked|spam|forbidden|zu viel|in \d+ (sekunde|minute|stunde)|erlaubt|erforderlich|\bmuss|gesperrt|ungültig|"
    r"zu (lang|kurz|groß)|bereits|\bregeln?\b|blockiert|verboten",
    re.I,
)
UNCLEAR = re.compile(r"went wrong|unexpected|server|connection|schiefgelaufen|unerwartet|verbindung", re.I)

WAIT = 120  # seconds for the answer to a sent post, one with files gets more

OPTIONS = (
    Option("subreddit", "Community", required=True, max_length=60, help="Name without r/. For your own profile: u_yourname."),
    Option("title", "Title", required=True, max_length=300),
    Option("flair", "Flair", max_length=64, help="Exactly as the community calls it. Many communities demand one."),
    Option("nsfw", "Not safe for work (18+)", kind="switch", default=False),
    Option("spoiler", "Spoiler", kind="switch", default=False),
)

LIMIT = 40_000


def community_name(value: object) -> str:
    """Accept what people paste: gaming, r/gaming, u/name or a whole address."""
    found = COMMUNITY.match(str(value).strip())
    if not found:
        raise Rejected(f"“{value}” is not the name of a Reddit community")
    return f"u_{found[2]}" if (found[1] or "").lower() in ("u", "user") else found[2]


def problems(_type: str, _text: str, _link: str, options: dict) -> list[str]:
    try:
        if options.get("subreddit"):  # an empty field is reported as missing
            community_name(options["subreddit"])
    except Rejected as error:
        return [str(error)]
    return []


def final_text(post_type: str, text: str, link: str) -> str:
    """The text as it is typed. A link post has its own field for the link, in all others it follows the text."""
    text = text.replace("\r\n", "\n").strip()
    if post_type != "link" and left_out(text, link):
        text = f"{text}\n\n{link}".strip()
    # Without the space, Enter picks a suggestion from the list that opens after r/name, u/name or @name.
    return re.sub(r"(?m)((?:\b[ru]/|@)\w+)$", r"\1 ", text)


PLATFORM = Platform(
    key="reddit",
    name="Reddit",
    color="#ff4500",
    method="browser",
    login_url="https://www.reddit.com/login",
    login_cookies=(("reddit.com", "reddit_session"),),
    risk="medium",
    risk_note=(
        "Reddit wants a human behind each post and asks accounts that look automated for proof. Assist mode fills in the post and"
        " lets you press the button. Many communities also ban advertising: read their rules before you post."
    ),
    default_mode="assist",
    daily_limit=5,
    min_gap_minutes=30,
    text_length=length,
    measure=lambda post_type, text, link, _options: length(final_text(post_type, text, link)),
    problems=problems,
    types=(
        PostType(
            key="text", label="Text post", rule=MediaRule(max_count=0), max_text=LIMIT, options=OPTIONS, alt_text="",
        ),
        PostType(
            key="link", label="Link post", rule=MediaRule(max_count=0), max_text=LIMIT, needs_link=True, options=OPTIONS, alt_text="",
            note="Needs a link. The text is optional, and some communities do not show it.",
        ),
        PostType(
            key="media",
            label="Images or video",
            # The limits for videos are the commonly quoted ones, Reddit documents none.
            rule=MediaRule(min_count=1, max_count=20, max_videos=1, mixed=False, max_width=4096, image_mb=20, video_mb=1000, max_seconds=900, image_format="keep"),
            max_text=LIMIT,
            alt_text="",
            options=OPTIONS,
            note="Up to 20 images or one video. The community must allow them.",
        ),
    ),
)


async def publish(job: Job) -> Result:
    community = community_name(job.option("subreddit"))
    title = " ".join(job.title.split())
    if not title:
        raise Rejected("Reddit needs a title")
    if length(title) > 300:
        raise Rejected("the title is too long for Reddit (limit 300)")
    if job.post_type == "link" and not job.link:
        raise Rejected("a link post needs a link")
    if job.post_type == "media" and len(job.files) > 1 and any(file.kind == "video" for file in job.files):
        raise Rejected("Reddit takes only one video per post")
    text = final_text(job.post_type, job.text, job.link)
    if length(text) > LIMIT:
        raise Rejected(f"the text is too long for Reddit (limit {LIMIT}, the link counts too)")
    warnings: list[str] = []
    kind = {"text": "TEXT", "link": "LINK", "media": "IMAGE"}[job.post_type]
    async with tab(job, f"https://www.reddit.com/r/{community}/submit?type={kind}") as web:
        await web.click_if("cookies")
        await web.find("title", 40)
        await _choose_type(web, job, community)
        await web.fill("title", title)
        if job.post_type == "link":
            await web.fill("link", job.link)
            await web.page.keyboard.press("Tab")  # the address is checked when the field loses the focus
        if job.files:
            await web.upload("file", [file.path for file in job.files])
        if text:
            await _write(web, job, text, warnings)
        await _tag(web, job, community, warnings)
        button = await _ready(web, job.patience)
        before, started = await _messages(web, "problem"), time.time()
        job.commit(warnings)
        await button.click()
        return Result(await _posted(web, community, title, before, started, WAIT * 10 if job.files else WAIT), warnings)


async def _choose_type(web: Web, job: Job, community: str) -> None:
    name = f"tab_{job.post_type}"
    if not await web.seen(name, 5):
        return  # the address already asked for the right type
    button = await web.find(name)
    if await button.is_disabled():
        raise Rejected(f"r/{community} does not allow this type of post")
    if await button.get_attribute("aria-selected") != "true":
        await button.click()


async def _write(web: Web, job: Job, text: str, warnings: list[str]) -> None:
    if job.post_type != "text" and not await web.seen("body", 5):
        warnings.append(f"Reddit offered no field for the text in this {job.post_type} post, so it is missing.")
        return
    await web.fill("body", text)


async def _tag(web: Web, job: Job, community: str, warnings: list[str]) -> None:
    """Flair, NSFW and spoiler share one dialog."""
    flair = str(job.option("flair")).strip()
    switches = [name for name in ("nsfw", "spoiler") if job.option(name, False)]
    if not flair and not switches:
        return
    if not switches and not await web.seen("tags_open", 8):
        warnings.append(f"r/{community} offers no flair, so the post has none.")
        return
    await web.click("tags_open")
    await web.find("tags_apply")
    if flair:
        await _choose_flair(web, flair, community)
    for name in switches:  # never post without these: a missing 18+ mark breaks the rules of Reddit
        switch = await web.find(name, 10)
        if not await _is_on(switch):
            await switch.click()
        if not await _is_on(switch):
            raise PageChanged(f"the switch “{name}” cannot be turned on in r/{community}")
    await web.click("tags_apply")
    if not await web.gone("tags_apply", 10):
        raise PageChanged("the dialog for flair and tags did not close")


async def _choose_flair(web: Web, flair: str, community: str) -> None:
    await web.click_if("flair_all")
    await web.seen("flair_rows", 10)
    rows = web.locate("flair_rows").filter(visible=True)
    names = [" ".join(name.split()) for name in await rows.all_inner_texts()]
    lower = [name.lower() for name in names]
    if flair.lower() not in lower:
        known = ", ".join(name for name in names if name)[:300] or "none"
        raise Rejected(f"r/{community} has no flair called “{flair}”. It offers: {known}")
    await rows.nth(lower.index(flair.lower())).click()


async def _is_on(switch: Locator) -> bool:
    return await switch.evaluate("e => e.checked === true || e.hasAttribute('checked') || e.getAttribute('aria-checked') === 'true'")


async def _ready(web: Web, seconds: float) -> Locator:
    """The button works as soon as the upload is finished. Stop early when Reddit refuses a file."""
    await web.find("send", 30)
    end = asyncio.get_running_loop().time() + seconds
    while True:
        if await web.seen("upload_error"):
            raise Rejected(f"Reddit refused the file: {' '.join(await _messages(web, 'upload_error'))}")
        try:
            return await web.enabled("send", 5)
        except PageChanged:
            if asyncio.get_running_loop().time() < end:
                continue
            if messages := await _messages(web, "problem"):
                raise Rejected(f"Reddit does not accept the post: {' '.join(messages)[:300]}") from None
            raise


async def _messages(web: Web, name: str) -> list[str]:
    texts = await web.locate(name).filter(visible=True).all_inner_texts()
    return [" ".join(text.split())[:300] for text in texts if text.strip()]


async def _posted(web: Web, community: str, title: str, before: list[str], started: float, seconds: float) -> str:
    """Wait until Reddit shows the new post and return its address. That the form is gone proves nothing."""
    clock, left, message = asyncio.get_running_loop().time, False, ""
    end = clock() + seconds
    while clock() < end:
        await web.page.wait_for_timeout(500)
        url = web.page.url
        if found := POSTED.search(url):
            return f"https://www.reddit.com/r/{community}/comments/{found[1] or found[2]}/"
        if re.search(str(web.table["signed_out_url"]), url):
            raise RuntimeError("Reddit signed out while the post was being sent")
        if not left and not urlsplit(url).path.rstrip("/").endswith("/submit"):
            left, end = True, min(end, clock() + WAIT)  # the files have arrived, now it cannot take long
        try:
            if left:
                # While Reddit still converts a video, it goes to the community instead of the post.
                if path := await _own_post(web, title, started):
                    return f"https://www.reddit.com{path}"
                continue
            for message in [text for text in await _messages(web, "problem") if text not in before]:
                reason = message.replace(title, "").replace(community, "")  # these words are from the user
                if CLEAR_NO.search(reason) and not UNCLEAR.search(reason):
                    raise Rejected(f"Reddit answered: {message}")
        except PlaywrightError:
            continue  # the page is just changing
    raise RuntimeError("Reddit left the form, but the new post is nowhere to be seen" if left else f"Reddit did not confirm the post. {message}".strip())


async def _own_post(web: Web, title: str, started: float) -> str:
    """Many people use the same title every day, so only a post of the last minutes is the new one."""
    posts = web.locate("own_post", title=title)
    for path, created in await posts.evaluate_all("all => all.map(e => [e.getAttribute('permalink'), e.getAttribute('created-timestamp')])"):
        try:
            if path and datetime.fromisoformat(created or "").timestamp() > started - 300:  # the clock of this machine may be a bit off
                return path
        except ValueError:
            pass
    return ""


DRIVER = Driver(PLATFORM, publish)
