"""Threads through the normal website."""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, quote

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Request

from ..media import MediaRule
from ..web import Web, tab
from ._meta import Answers, close_popups, confirmed, created_media, signed_in, typed
from ._page import length
from .base import Driver, DriverError, Job, Option, PageChanged, Platform, PostType, Rejected, Result, answers_of, left_out
from .x import ANSWER, ANSWERS, poll_arrived, poll_of, problems, read_poll, split_thread

HOME = "https://www.threads.com/"
CREATE = "/api/v1/media/configure"
LIMIT = 500
ATTACH_SECONDS = 90
WAIT = 180  # seconds for the answer to a sent part, files get more


def longest_part(text: str) -> int:
    return max(length(part) for part in split_thread(text))


def final_parts(text: str, link: str) -> list[str]:
    """What is typed into the fields of the editor. The link goes to the end of the last part. Several empty lines become
    one, because pressing Enter three times is said to start the next part."""
    parts = [re.sub(r"\n\s*\n\s*\n", "\n\n", part) for part in split_thread(text.replace("\r\n", "\n"))]
    return [*map(typed, parts[:-1]), typed(parts[-1], left_out(text, link))]


def measure(_post_type: str, text: str, link: str, _options: dict) -> int:
    return max(length(part) for part in final_parts(text, link))


PLATFORM = Platform(
    key="threads",
    name="Threads",
    color="#000000",
    method="browser",
    login_url="https://www.threads.com/login",
    login_cookies=(("threads.com", "sessionid"), ("threads.net", "sessionid")),
    risk="medium",
    risk_note=(
        "Meta's terms forbid automated access without permission. Many similar posts in a short time are known to lock new"
        " accounts, so keep a distance between posts and vary the text."
    ),
    daily_limit=10,
    min_gap_minutes=15,
    text_length=longest_part,
    measure=measure,
    problems=problems,
    types=(
        PostType(
            key="post",
            label="Post or thread",
            rule=MediaRule(max_count=10, min_aspect=0.1, max_aspect=10, max_width=1440, video_mb=1000, max_seconds=300, image_format="keep"),
            max_text=LIMIT,
            alt_text="",
            options=(Option("topic", "Topic", max_length=50, help="One topic, written exactly as Threads suggests it."),),
            note="A line with only --- starts the next part of a thread. The media goes to the first part.",
        ),
        PostType(
            key="poll",
            label="Poll",
            rule=MediaRule(max_count=0),
            max_text=LIMIT,
            needs_text=True,
            alt_text="",
            options=(answers_of(ANSWERS, ANSWER),),
            note="The text is the question. A poll on Threads always runs for 24 hours.",
        ),
    ),
)


async def publish(job: Job) -> Result:
    parts = final_parts(job.text, job.link)
    if measure(job.post_type, job.text, job.link, job.options) > LIMIT:
        raise Rejected(f"a part of the text, with the link, is too long for Threads (limit {LIMIT})")
    poll = poll_of(job) if job.post_type == "poll" else []
    # The documented address needs a text. It damages emoji, so the text is typed again below. A link shows a preview with
    # a picture, which looks like a file that arrived. So the files come first, and until then the text is only a dot.
    start = "." if job.files else parts[0]
    async with tab(job, f"{HOME}intent/post" + (f"?text={quote(start, safe='')}" if parts[0] else "")) as web:
        await signed_in(web, "editor", "compose")
        await close_popups(web)
        if not await web.seen("text", 10, n="0"):
            await web.click("compose")
        if job.files:
            await _attach(web, job)
        await web.fill("text", parts[0], n="0")
        written, _ = await read_poll(web) if poll else ("", [])
        if poll:
            await _add_poll(web, poll)
        warnings = []
        if not poll and job.option("topic") and not await _topic(web, str(job.option("topic")).strip().lstrip("#")):
            warnings.append("The topic could not be set.")
        for number, part in enumerate(parts[1:], start=1):
            await web.click("add_part")
            await web.fill("text", part, n=str(number))
        button = await web.enabled("send", job.patience, "upload_error" if job.files else "")
        if poll:
            await poll_arrived(web, written, poll)
        asked: list[str] = []
        answers = await Answers(web, lambda request: _creates(request, asked)).start()
        job.commit(warnings)
        await button.click()
        video = any(file.kind == "video" for file in job.files)
        first = await confirmed(web, answers, _judge, "Threads", max(WAIT, job.patience) if video else WAIT)
        if first and len(parts) > 1:
            warnings += await _rest(web, answers, len(parts))
        if any(file.alt for file in job.files):
            warnings.append("Image descriptions are not supported on Threads yet.")
        if poll and not _has_poll(first, asked, poll):
            warnings.append("The post is online, but Threads did not confirm that the poll is in it. Have a look.")
        return Result(_address(first), warnings)


def _creates(request: Request, asked: list[str]) -> bool:
    """Is this the request that creates the post? What it holds is kept, because it tells whether the poll went along."""
    if CREATE not in request.url:
        return False
    asked.append(request.post_data or "")
    return True


async def _add_poll(web: Web, given: list[str]) -> None:
    """Three fields appear, the last one for another answer. As soon as it holds text, a fourth one follows."""
    if not await web.seen("poll_button", 10):
        await web.click_if("poll_menu")  # some accounts are said to have the button in there
    await web.click("poll_button", 10)
    for number, answer in enumerate(given, start=1):
        await (await web.find("poll_choice", 10, n=str(number))).fill(answer)


def _has_poll(media: dict, asked: list[str], given: list[str]) -> bool:
    """Threads repeats the poll in its answer. If it does not, the request tells whether the poll went along."""
    if shown := _answers_in(media.get("caption_add_on")):
        return shown == given
    return any(_answers_in(parse_qs(body).get("caption_add_on", [""])[0]) == given for body in asked)


def _answers_in(added: dict | str | None) -> list[str]:
    try:
        return [answer["text"] for answer in (json.loads(added) if isinstance(added, str) else added)["poll"]["tallies"]]
    except (KeyError, TypeError, ValueError):
        return []


def _judge(status: int, body: dict) -> dict | None:
    return created_media("Threads", status, body)


async def _rest(web: Web, answers: Answers, total: int) -> list[str]:
    """The parts of a thread are sent one after the other. Closing the page too early would cut it off."""
    for number in range(1, total):
        try:
            if not await confirmed(web, answers, _judge, "Threads", WAIT, online=True):
                break  # the page itself said that everything is posted
        except (DriverError, RuntimeError) as error:
            return [f"Only the first {number} of {total} parts are online for certain ({error})."]
    return []


def _address(media: dict) -> str:
    code, user = media.get("code"), (media.get("user") or {}).get("username")
    return f"{HOME}@{user}/post/{code}" if code and user else ""


async def _attach(web: Web, job: Job) -> None:
    pictures = web.locate("media")
    before = await pictures.count()
    await web.upload("file", [file.path for file in job.files])
    for _ in range(ATTACH_SECONDS * 2):
        if await web.seen("upload_error"):
            raise Rejected(f"Threads refused the file: {(await web.locate('upload_error').first.inner_text()).strip()[:200]}")
        if await pictures.count() >= before + len(job.files):
            return
        await web.page.wait_for_timeout(500)
    raise PageChanged(f"only {await pictures.count() - before} of {len(job.files)} files appeared in the post")


async def _topic(web: Web, topic: str) -> bool:
    if not await web.click_if("topic", 5):
        return False
    try:
        field = web.locate("topic_input").filter(visible=True).first
        await field.fill(topic, timeout=5000)
        await web.locate("topic_choice", topic=topic).filter(visible=True).first.click(timeout=8000)
        return True
    except PlaywrightError:
        await web.click("text", n="0")  # closes the list of suggestions
        return False


DRIVER = Driver(PLATFORM, publish)
