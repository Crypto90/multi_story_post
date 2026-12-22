"""X (Twitter) through the normal website.

X forbids scripting its website and names permanent suspension as the consequence, so this account type starts
in assist mode: Castwerk fills in the post, the user presses the button. Automatic mode is the user's choice.
"""

from __future__ import annotations

import re
import time
import unicodedata

from ..media import MediaRule
from ..web import BAD_FILE, Web, tab
from ._page import REFUSED, close_lists, listen
from .base import Driver, DriverError, Job, Option, PageChanged, Platform, PostType, Rejected, Result, left_out, text_limit

# X makes links of addresses without https too, but not of the end of an e-mail address. Punctuation at the end is not a part of them.
URL = re.compile(
    r"https?://\S*[\w/=&%#~+-]|(?<![@\w.-])[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|info|de|at|ch|eu|fr|nl|be|uk|us|tv|io|gg|me|co|app|dev|live|shop|xyz)(?:\.[a-z]{2})?\b"
    r"(?:[/?#:]\S*[\w/=&%#~+-])?",
    re.I,
)
SIGN = "[\u2190-\u2bff\U0001f000-\U0001faff][\ufe0f\U0001f3fb-\U0001f3ff\U000e0020-\U000e007f]*"
EMOJI = re.compile(f"[\U0001f1e6-\U0001f1ff]{{2}}|[0-9#*]\ufe0f?\u20e3|{SIGN}(?:\u200d{SIGN})*")  # flags, keys, and families of several signs
CREATE = re.compile(r"/graphql/[^/]+/Create(Note)?Tweet\b")  # long posts of X Premium are “notes”
SENT = re.compile(r"\b(was|were) sent|(wurde|wurden) (gesendet|gepostet|veröffentlicht)", re.I)
LIMIT = 280
WAIT = 60  # seconds for a word about the post
LINK_SECONDS = 4  # between “Your post was sent” and the address of the post
PREVIEW_SECONDS = 60  # until every file has a preview


def weighted_length(text: str) -> int:
    """X counts a link as 23, and emoji and most non-Latin characters as 2."""
    links = len(URL.findall(text))
    rest = unicodedata.normalize("NFC", URL.sub("", text))
    rest = re.sub("[\u200d\ufe0f\U0001f3fb-\U0001f3ff]", "", EMOJI.sub("🎉", rest))
    light = sum(1 for c in rest if ord(c) <= 0x10FF or 0x2000 <= ord(c) <= 0x200D or 0x2010 <= ord(c) <= 0x201F or 0x2032 <= ord(c) <= 0x2037)
    return links * 23 + light + (len(rest) - light) * 2


def split_thread(text: str) -> list[str]:
    """A line with only --- starts the next part of a thread."""
    return [part.strip() for part in re.split(r"\n\s*---\s*(?:\n|$)", text) if part.strip()] or [""]


def longest_part(text: str) -> int:
    return max(weighted_length(part) for part in split_thread(text))


def final_parts(text: str, link: str) -> list[str]:
    """What is typed in the end. The link goes to the last part."""
    parts = split_thread(text)
    if left_out(text, link):
        parts[-1] = f"{parts[-1]}\n{link}".strip()
    return [close_lists(part) for part in parts]


def measure(_post_type: str, text: str, link: str, _options: dict) -> int:
    return max(weighted_length(part) for part in final_parts(text, link))


PLATFORM = Platform(
    key="x",
    name="X",
    color="#111111",
    method="browser",
    login_url="https://x.com/login",
    login_cookies=(("x.com", "auth_token"), ("twitter.com", "auth_token")),
    risk="high",
    risk_note=(
        "X forbids automating its website and threatens permanent suspension. Assist mode fills in the post and lets"
        " you press the button. Switch to automatic only if you accept that risk."
    ),
    default_mode="assist",
    daily_limit=15,
    min_gap_minutes=10,
    text_length=longest_part,
    measure=measure,
    types=(
        PostType(
            key="post",
            label="Post or thread",
            rule=MediaRule(max_count=4, image_mb=5, video_mb=512, min_seconds=0.5, max_seconds=140, min_aspect=1 / 3, max_aspect=3, image_format="keep"),
            max_text=LIMIT,
            note="A line with only --- starts the next part of a thread. The media goes to the first part. Only a single picture can have a description.",
        ),
    ),
    account_options=(
        Option("max_text", "Longest post", max_length=6, help=f"Empty: {LIMIT} characters. With X Premium you can enter more, up to 25000."),
    ),
)


async def publish(job: Job) -> Result:
    parts = final_parts(job.text, job.link)
    if measure(job.post_type, job.text, job.link, job.options) > text_limit(LIMIT, job.options):
        raise Rejected("with everything that is added to it, the text is too long for X")
    async with tab(job, "https://x.com/compose/post") as web:
        await web.find("text", 30, n="0", position="1")
        for number, part in enumerate(parts):
            if number:
                await web.click("add_part")
            await web.fill("text", part, n=str(number), position=str(number + 1))
            if number == 0 and job.files:
                await _attach(web, job)
        button = await web.enabled("send", job.patience)
        await button.click(trial=True)  # find out now whether something covers the button, not after commit()
        await _stop_if_refused(web)
        if (there := await web.locate("attachment").count()) < len(job.files):
            raise DriverError(f"X kept only {there} of {len(job.files)} files")
        answers = listen(web.page, CREATE)
        old = {*await _every(web, "toast", "innerText"), *await _every(web, "sent", "href")}
        job.commit()
        await button.click()
        return await _confirmed(web, answers, len(parts), old)


async def _confirmed(web: Web, answers: list[dict], parts: int, old: set[str]) -> Result:
    """Every part of a thread has its own request. The answer tells more than the page, and is 200 for a refusal too."""
    online: list[str] = []
    said, sent = "", 0.0
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        while answers:
            answer = answers.pop(0)
            if url := _address(answer):
                online.append(url)
                end = time.monotonic() + WAIT  # a long thread takes its time
                continue
            said = _errors(answer) or said
            if REFUSED.search(said):
                if online:
                    raise RuntimeError(f"X took only {len(online)} of {parts} parts of the thread and answered: {said}")
                raise Rejected(f"X answered: {said}")
        if len(online) >= parts:
            return Result(online[0])
        if links := [link for link in await _every(web, "sent", "href") if link not in old]:
            return Result(online[0] if online else links[0])
        for message in await _every(web, "toast", "innerText"):
            if message in old:
                continue
            if SENT.search(message):
                sent = sent or time.monotonic()
            elif parts == 1 and REFUSED.search(message):  # in a thread it could be about the second part
                raise Rejected(f"X answered: {message}")
            else:
                said = said or message
        if sent and time.monotonic() - sent > LINK_SECONDS:
            return Result(online[0] if online else "", [] if online else ["X showed no link to the post."])
        await web.page.wait_for_timeout(400)
    if online:
        raise RuntimeError(f"X confirmed only {len(online)} of {parts} parts of the thread")
    raise RuntimeError("X did not confirm the post" + (f". It says: {said}" if said else ""))


async def _every(web: Web, name: str, what: str) -> list[str]:
    return await web.locate(name).evaluate_all("(list, what) => list.map(e => (e[what] || '').trim().replace(/\\s+/g, ' ')).filter(Boolean)", what)


def _address(body: dict) -> str:
    """The address of the post that an answer reports, or '' when it reports none."""
    data = body.get("data") or {}
    post = _dig(data, "create_tweet", "tweet_results", "result") or _dig(data, "notetweet_create", "tweet_results", "result")
    post = post.get("tweet") or post  # one level deeper when X limits who may see it
    if not post.get("rest_id"):
        return ""
    user = _dig(post, "core", "user_results", "result")
    name = _dig(user, "core").get("screen_name") or _dig(user, "legacy").get("screen_name") or "i"  # X forwards /i/ to the right name
    return f"https://x.com/{name}/status/{post['rest_id']}"


def _dig(value: dict, *keys: str) -> dict:
    for key in keys:
        value = value.get(key) or {}
    return value


def _errors(body: dict) -> str:
    return "; ".join(str(error.get("message") or "") for error in body.get("errors") or [] if isinstance(error, dict))[:300]


async def _attach(web: Web, job: Job) -> None:
    """X shows the preview at once and may drop the file much later, with a message that disappears after a few seconds."""
    await web.upload("file", [file.path for file in job.files])
    start = time.monotonic()
    calm = 0
    while calm < 3:  # the progress bar may come a moment after the preview
        await web.page.wait_for_timeout(400)
        await _stop_if_refused(web)
        waited = time.monotonic() - start
        there = await web.locate("attachment").count()
        if await web.locate("uploading").filter(visible=True).count():
            calm = 0
            if waited > job.patience:
                raise DriverError("the upload to X did not finish in time")
        elif there < len(job.files):
            calm = 0
            if waited > PREVIEW_SECONDS:
                raise (DriverError if there else PageChanged)(f"X shows only {there} of {len(job.files)} files")
        else:
            calm += 1
    alts = [file.alt for file in job.files if file.alt and file.kind == "image"]
    if not alts:
        return
    if len(job.files) > 1:
        job.log("Image descriptions for several images are not supported on X yet", "warning")
    elif await web.click_if("alt_button"):
        await web.fill("alt_input", alts[0][:1000])
        await web.click("alt_save")
    else:
        job.log("X showed no field for the image description", "warning")


async def _stop_if_refused(web: Web) -> None:
    error = web.locate("upload_error").filter(visible=True)
    if await error.count():
        message = " ".join((await error.first.inner_text()).split())[:200]
        raise (Rejected if BAD_FILE.search(message) else DriverError)(f"X did not take the file: {message}")


DRIVER = Driver(PLATFORM, publish)
