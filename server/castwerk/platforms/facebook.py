"""Facebook through the normal website: the user's own profile or a Page.

Facebook has no interface for personal profiles, and stories have no documented way through the website, so
only posts and reels are offered. Every video that is posted on the website becomes a reel by itself.
"""

from __future__ import annotations

import re

from playwright.async_api import Request

from ..media import MediaRule
from ..web import Web, tab
from ._meta import Answers, close_popups, confirmed, refuse, signed_in, typed
from ._page import length
from .base import Driver, Job, NeedsHuman, NeedsLogin, Option, PageChanged, Platform, PostType, Rejected, Result

HOME = "https://www.facebook.com/"
LIMIT = 63_206
WAIT = 300  # seconds for the answer to a sent post, a video gets more
ADDRESS = re.compile(r"^(?:https?://)?(?:[\w-]+\.)?facebook\.com/(?P<path>[^#]+)$|^@?(?P<name>[\w.-]+)$", re.I)
AUDIENCE = "On your own profile the post gets the audience you chose last on Facebook, so set it once by hand."


def measure(_post_type: str, text: str, link: str, _options: dict) -> int:
    return length(typed(text, link))


def problems(_post_type: str, _text: str, _link: str, options: dict) -> list[str]:
    try:
        page_address(str(options.get("page") or ""))
    except Rejected as error:
        return [str(error)]
    return []


PLATFORM = Platform(
    key="facebook",
    name="Facebook",
    color="#1877f2",
    method="browser",
    login_url="https://www.facebook.com/login",
    login_cookies=(("facebook.com", "c_user"),),
    risk="medium",
    risk_note=(
        "Facebook's terms forbid automated access without permission. It may ask you to confirm your identity or lock the"
        " account for a while, and a locked profile also locks you out of the Pages it manages."
    ),
    daily_limit=8,
    min_gap_minutes=15,
    text_length=length,
    measure=measure,
    problems=problems,
    types=(
        PostType(
            key="post",
            label="Post",
            rule=MediaRule(max_count=10, max_videos=1, mixed=False, max_width=2048, video_mb=4000, max_seconds=14_400),
            max_text=LIMIT,
            alt_text="",
            note=f"Text, link, up to 10 photos or one video. {AUDIENCE}",
        ),
        PostType(
            key="reel",
            label="Reel",
            rule=MediaRule(
                kinds=("video",), min_count=1, max_count=1, min_aspect=9 / 16, max_aspect=9 / 16, target_aspect=9 / 16,
                max_width=1080, video_mb=4000, min_seconds=3, max_seconds=14_400, still_seconds=8,
            ),
            max_text=LIMIT,
            alt_text="",
            note=f"Facebook shows every video as a reel, this type makes it vertical. {AUDIENCE}",
        ),
    ),
    account_options=(
        Option(
            "page", "Address of your Page",
            help="For example https://www.facebook.com/mypage. Empty = your own profile. Add the account once more for every further Page.",
        ),
    ),
)


def page_address(value: str) -> str:
    """Accept what people paste: a full address, one without https, or only the name of the Page. Nothing = the own profile."""
    if not value.strip():
        return ""
    found = ADDRESS.match(value.strip())
    if not found:
        raise Rejected(f"“{value}” in the settings of the account is not the address of a Facebook Page")
    return HOME + (found["path"] or found["name"]).strip("/")


async def publish(job: Job) -> Result:
    if len(job.files) > 1 and any(file.kind == "video" for file in job.files):
        raise Rejected("Facebook takes one video per post")
    text, page = typed(job.text, job.link), page_address(str(job.option("page")))
    if length(text) > LIMIT:
        raise Rejected("with the link the text is too long for Facebook")
    async with tab(job, page or HOME) as web:
        await signed_in(web, "composer", "switch")
        await close_popups(web)
        await _act_as(web, page)
        await web.click("composer")
        await web.find("text", 30)
        if job.files:
            await _attach(web, job)
        if text:
            await web.fill("text", text)
            if not job.files and "://" in text:
                await web.page.wait_for_timeout(4000)  # Facebook loads the preview of the link
        await _last_step(web)
        button = await web.enabled("send", job.patience, "upload_error" if job.files else "")
        answers = await Answers(web, _creates_post).start()
        job.commit()
        await button.click()
        post = await confirmed(web, answers, _judge, "Facebook", WAIT * (3 if any(file.kind == "video" for file in job.files) else 1))
        return Result(post.get("url", ""))


async def _act_as(web: Web, page: str) -> None:
    """Facebook posts as whoever the browser is switched to. The cookie i_user exists only while that is a Page."""

    async def is_page() -> bool:
        return any(cookie["name"] == "i_user" for cookie in await web.page.context.cookies(HOME))

    if not page:
        if await is_page():
            raise NeedsHuman(
                "this browser is switched to a Page, so the post would not appear on your own profile",
                hint="Open the account and switch back to your profile, or enter the address of the Page in its settings.",
            )
        return
    if await web.seen("switch", 3):
        for _ in range(2):  # the button on the Page, then sometimes a question
            if await web.click_if("switch", 4):
                await web.page.wait_for_timeout(2500)
        await web.goto(page)
    if not await is_page():
        raise NeedsHuman("could not switch to your Page", hint="Open the account, click your profile picture and switch to the Page, then try again.")


async def _attach(web: Web, job: Job) -> None:
    await web.upload("file", [file.path for file in job.files])
    if await web.first_of(["media", "upload_error"], 120) != "media":
        problem = web.locate("upload_error").filter(visible=True).first
        if await problem.count() and (message := (await problem.inner_text()).strip()):
            raise Rejected(f"Facebook refused the file: {message[:300]}")
        raise PageChanged("the file did not appear in the post")
    if not await web.gone("uploading", web.job.patience):
        raise PageChanged("the upload to Facebook did not finish")


async def _last_step(web: Web) -> None:
    """A profile posts directly from the editor. A Page shows a second step with settings first."""
    for _ in range(3):
        if await web.first_of(["send", "next"], 60) != "next":
            break
        await (await web.enabled("next", web.job.patience, "upload_error" if web.job.files else "")).click()
        if await web.seen("send", 25):  # the old buttons stay for some seconds, so do not press them again too early
            break
    if await web.seen("paid_switch"):
        await web.click("paid_switch")
        if not await web.gone("paid_switch", 5):
            raise PageChanged("Facebook wants to turn this post into a paid advert, and that could not be switched off")


def _creates_post(request: Request) -> bool:
    return "/api/graphql" in request.url and b"ComposerStoryCreateMutation" in (request.post_data_buffer or b"")


def _judge(status: int, body: dict) -> dict | None:
    created = (body.get("data") or {}).get("story_create") or {}
    story = created.get("story") or {}
    number = created.get("post_id") or story.get("post_id") or story.get("legacy_story_hideable_id")
    if status < 400 and (number or story.get("url") or story.get("id") or created.get("story_id")):
        return {"url": story.get("url") or (f"{HOME}{number}" if number else "")}
    if body.get("error") == 1357001:
        raise NeedsLogin("this account is signed out")
    errors = body.get("errors")
    first = errors[0] if isinstance(errors, list) and errors else {}
    told = [body.get("errorSummary"), body.get("errorDescription"), first.get("summary"), first.get("description")]
    refuse("Facebook", ": ".join(str(words) for words in told if words) or str(first.get("message") or ""), status)


DRIVER = Driver(PLATFORM, publish)
