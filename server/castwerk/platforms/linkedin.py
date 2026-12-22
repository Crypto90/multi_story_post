"""LinkedIn through the normal website.

LinkedIn has a free official interface, but it needs a developer app linked to a company page and a new sign-in every
60 days. The website needs neither. Its rules forbid automation, so this account type starts in assist mode.

What makes this page special: its buttons react to the click event itself and not reliably to a real mouse, hence
_press(). The button for media only exists while the editor is empty, so files come before the text.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ..media import MediaRule
from ..web import Web, tab
from ._page import REFUSED, close_lists, length
from .base import Driver, Job, NeedsHuman, Option, PageChanged, Platform, PostType, Rejected, Result, left_out

LIMIT, ALT = 3000, 1000
WAIT = 90  # seconds for the answer to a sent post, a video gets more
COMPANY = re.compile(r"^(?:(?:https?://)?(?:\w+\.)?linkedin\.com/company/([\w%-]+)(?:[/?].*)?|([\w%-]+))$", re.I)
CHECK = re.compile(r"^https?://[^/]*linkedin\.com/checkpoint/", re.I)
POSTED = re.compile(r"\bsuccess|\b(has been|is now|was) (posted|shared|published|live)|erfolgreich|wurde (gepostet|geteilt|veröffentlicht)", re.I)
# These take the good news back: “Your video was uploaded successfully” says nothing about the post.
NOT_YET = re.compile(r"\bnot\b|n.t\b|\bnicht\b|upload|process|hochgeladen|verarbeitet", re.I)
# A bare “not” is no problem: “Your video is uploading. Don't close this page.”
PROBLEM = re.compile(
    r"\b(could|did|does|was|were|is|are|has|have) ?(n.t| not)\b|\bcan(.t|not| not)\b|unable|fail|error|wrong|try again|"
    r"\b(konnten?|kann|können|wurden?|hat)\b[^.!?]*\bnicht\b|fehler|fehlgeschlagen|schiefgelaufen|erneut",
    re.I,
)


def confirms(toast: str) -> bool:
    return bool(POSTED.search(toast) and not NOT_YET.search(toast) and not PROBLEM.search(toast))


def final_text(text: str, link: str) -> str:
    """What is typed. Without the space after a hashtag or a name at the end of a line, the Enter key picks a suggestion
    from the list that opens there."""
    text = text.replace("\r\n", "\n").strip()
    if left_out(text, link):
        text = f"{text}\n\n{link}".strip()
    return close_lists(text)


def measure(_post_type: str, text: str, link: str, _options: dict) -> int:
    return length(final_text(text, link))


def problems(_post_type: str, _text: str, _link: str, options: dict) -> list[str]:
    try:
        company_name(options.get("company") or "")
    except Rejected as error:
        return [str(error)]
    return []


PLATFORM = Platform(
    key="linkedin",
    name="LinkedIn",
    color="#0a66c2",
    method="browser",
    login_url="https://www.linkedin.com/login",
    login_cookies=(("linkedin.com", "li_at"),),
    risk="medium",
    risk_note=(
        "The user agreement of LinkedIn forbids tools that automate the website, and LinkedIn restricts accounts it catches."
        " Assist mode fills in the post and lets you press the button. Switch to automatic only if you accept that risk."
    ),
    default_mode="assist",
    daily_limit=4,
    min_gap_minutes=60,
    text_length=length,
    measure=measure,
    problems=problems,
    account_options=(
        Option("company", "Company page", max_length=200, help="Only to post as a page you manage: https://www.linkedin.com/company/… Empty = your own profile."),
    ),
    types=(
        PostType(
            key="post",
            label="Post",
            # The shape limits of LinkedIn (1:2.4 to 2.4:1) are only for videos, so they are not part of the rule.
            rule=MediaRule(max_count=20, max_videos=1, mixed=False, image_mb=5, video_mb=5000, min_seconds=3, max_seconds=900),
            max_text=LIMIT,
            note="Up to 20 images or one video. LinkedIn takes a description only for a single image so far.",
        ),
    ),
)


def company_name(value: str) -> str:
    value = str(value).strip()
    found = COMPANY.match(value)
    if value and not found:
        raise Rejected(f"“{value}” in the settings of the account is not the address of a LinkedIn company page")
    return (found[1] or found[2]) if found else ""


async def publish(job: Job) -> Result:
    text = final_text(job.text, job.link)
    if length(text) > LIMIT:
        raise Rejected("with the link the text is too long for LinkedIn")
    video = any(file.kind == "video" for file in job.files)
    if video and len(job.files) > 1:
        raise Rejected("LinkedIn takes only one video per post")
    company = company_name(job.option("company"))
    address = "https://www.linkedin.com/preload/sharebox/"
    if company:
        address = f"https://www.linkedin.com/company/{company}/admin/page-posts/published/?share=true"
    warnings: list[str] = []
    async with tab(job, address) as web:
        await _open(web, company)
        if job.files and not await _attach(web, job, warnings):
            await web.goto(address)
            await _open(web, company)
            await _attach(web, job, warnings, describe=False)
        if text:
            await _write(web, text)
            if "http" in text and not job.files:
                await web.page.wait_for_timeout(4000)  # the preview card of a link takes a moment
        button = await web.enabled("send", job.patience)
        before = await _shown(web)
        job.commit(warnings)
        await button.evaluate("e => e.click()")
        return Result(await _posted(web, before, max(WAIT, job.patience) if video else WAIT), warnings)


async def _open(web: Web, company: str) -> None:
    if CHECK.search(web.page.url):
        raise NeedsHuman("LinkedIn asks for a security check")
    await web.click_if("cookies")
    if company:
        if "/admin" not in web.page.url:
            raise Rejected(f"this LinkedIn account does not manage the page {company}")
        if not await web.seen("text", 12):
            await _press(web, "start_post")
    await web.find("text", 40)


async def _attach(web: Web, job: Job, warnings: list[str], describe: bool = True) -> bool:
    """Returns False when LinkedIn's dialog for descriptions crashed and took the draft with it."""
    paths = [file.path for file in job.files]
    try:
        async with web.page.expect_file_chooser(timeout=10_000) as waiting:
            await _press(web, "add_media")
        chooser = await waiting.value
    except PlaywrightTimeout:
        await web.upload("file", paths)
    else:
        await chooser.set_files(paths)
    if await web.first_of(["upload_error", "media_next"], 300) == "upload_error":
        raise Rejected("LinkedIn refused the file")
    await web.enabled("media_next", job.patience, "upload_error")
    alts = [file.alt for file in job.files if file.alt and file.kind == "image"]
    if describe and alts and len(job.files) == 1:
        if not await _describe(web, alts[0], warnings):
            return False
    elif describe and alts:
        warnings.append("Descriptions for several images are not supported on LinkedIn yet.")
    await _press(web, "media_next")
    await web.find("text", 60)
    return True


async def _describe(web: Web, alt: str, warnings: list[str]) -> bool:
    lost = "The description of the image could not be saved."
    if len(alt) > ALT:
        warnings.append(f"The description of the image was cut to {ALT} characters.")
    try:
        await _press(web, "alt_open", 5)
        await web.fill("alt_text", alt[:ALT], 5)
        await _press(web, "alt_save", 5)
        await web.find("media_next", 10)
    except (PageChanged, PlaywrightError):
        warnings.append(lost)
        return not await web.seen("crashed") and await web.seen("media_next")
    return True


async def _write(web: Web, text: str) -> None:
    """LinkedIn has two editors. Both keep empty lines only when they are typed with the Enter key."""
    editor = await web.find("text", 40)
    await editor.evaluate("e => e.focus()")
    await web.page.wait_for_timeout(300)
    await web.page.keyboard.press("ControlOrMeta+a")
    await web.page.keyboard.press("Delete")
    for number, line in enumerate(text.split("\n")):
        if number:
            await web.page.keyboard.press("Enter")
        if line:
            await web.page.keyboard.insert_text(line)
    await web.page.wait_for_timeout(500)
    if "".join((await editor.inner_text()).split()) != "".join(text.split()):
        raise PageChanged("the text did not arrive in the editor")


async def _press(web: Web, name: str, seconds: float = 20) -> None:
    await (await web.find(name, seconds)).evaluate("e => e.click()")


async def _shown(web: Web) -> list[Counter]:
    """The links to posts, the messages and the crashes on the page."""
    links = await web.locate("sent").filter(visible=True).evaluate_all("all => all.map(e => e.href.split('?')[0])")
    texts = [await web.locate(name).filter(visible=True).all_inner_texts() for name in ("toast", "crashed")]
    return [Counter(links), *(Counter(" ".join(text.split())[:300] for text in some) for some in texts)]


async def _posted(web: Web, before: list[Counter], seconds: float) -> str:
    """Wait for what LinkedIn says about the post and return its address, if there is one.

    A composer that closed proves nothing: the request, or a whole video, may still be on its way.
    """
    now = asyncio.get_running_loop().time
    end, said, doubt = now() + seconds, False, ""
    while now() < end:
        await web.page.wait_for_timeout(500)
        try:
            links, toasts, crashes = (new - old for new, old in zip(await _shown(web), before, strict=True))
        except PlaywrightError:
            continue  # the page is just changing
        good = [toast for toast in toasts if confirms(toast)]
        for toast in toasts.keys() - set(good):
            if REFUSED.search(toast):
                raise Rejected(f"LinkedIn answered: {toast}")
            if PROBLEM.search(toast) and not doubt:
                doubt, end = f"LinkedIn answered: {toast}", min(end, now() + WAIT)
        if links or said:
            return next(iter(links), "")
        said = bool(good)  # look once more, the link may follow a moment after the words
        if CHECK.search(web.page.url) or re.search(web.table["signed_out_url"], web.page.url):
            raise RuntimeError("LinkedIn asked for a new sign-in while the post was being sent")
        if crashes and not doubt:
            doubt, end = "LinkedIn stopped with an error while the post was being sent", min(end, now() + WAIT)
    if said:
        return ""
    raise RuntimeError(doubt or "LinkedIn did not confirm the post")


DRIVER = Driver(PLATFORM, publish)
