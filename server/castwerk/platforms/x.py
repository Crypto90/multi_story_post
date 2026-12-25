"""X (Twitter) through the normal website.

X forbids scripting its website and names permanent suspension as the consequence, so this account type starts
in assist mode: Castwerk fills in the post, the user presses the button. Automatic mode is the user's choice.
"""

from __future__ import annotations

import re
import time
import unicodedata

from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ..media import MediaRule
from ..web import BAD_FILE, Web, tab
from ._page import REFUSED, close_lists, length, listen
from .base import Driver, DriverError, Job, Option, PageChanged, Platform, PostType, Rejected, Result, answers, answers_of, left_out, text_limit

# X makes links of addresses without https too, but not of the end of an e-mail address. Punctuation at the end is not a part of them.
URL = re.compile(
    r"https?://\S*[\w/=&%#~+-]|(?<![@\w.-])[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|info|de|at|ch|eu|fr|nl|be|uk|us|tv|io|gg|me|co|app|dev|live|shop|xyz)(?:\.[a-z]{2})?\b"
    r"(?:[/?#:]\S*[\w/=&%#~+-])?",
    re.I,
)
SIGN = "[\u2190-\u2bff\U0001f000-\U0001faff][\ufe0f\U0001f3fb-\U0001f3ff\U000e0020-\U000e007f]*"
EMOJI = re.compile(f"[\U0001f1e6-\U0001f1ff]{{2}}|[0-9#*]\ufe0f?\u20e3|{SIGN}(?:\u200d{SIGN})*")  # flags, keys, and families of several signs
CREATE = re.compile(r"/graphql/[^/]+/Create(Note)?Tweet\b")  # long posts of X Premium are “notes”
CARD = re.compile(r"/cards/create\.json")  # X stores a poll first and then sends the post with the address of this “card”
SENT = re.compile(r"\b(was|were) sent|(wurde|wurden) (gesendet|gepostet|veröffentlicht)", re.I)
LIMIT = 280
ANSWERS, ANSWER = 4, 25  # of a poll
DAY = "1440"  # minutes
LENGTHS = (
    ("5", "5 minutes"), ("30", "30 minutes"), ("60", "1 hour"), ("360", "6 hours"), ("720", "12 hours"), (DAY, "1 day"), ("2880", "2 days"),
    ("4320", "3 days"), ("10080", "7 days"),
)
UNITS = {"d": 1440, "h": 60, "m": 1}
WAIT = 60  # seconds for a word about the post
LINK_SECONDS = 4  # between “Your post was sent” and the address of the post
PREVIEW_SECONDS = 60  # until every file has a preview
OPEN_SECONDS = 15  # until the address has opened the editor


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


def problems(post_type: str, text: str, _link: str, options: dict) -> list[str]:
    """What is wrong with a poll on X or Threads. Their fields for the answers count like JavaScript, not like the text of a post on X."""
    if post_type != "poll":
        return []
    over = {answer: length(answer) - ANSWER for answer in answers(options)}
    return [
        *(["a poll is a single post here, so leave out the lines with ---"] if len(split_thread(text)) > 1 else []),
        *(f"the answer “{answer}” is {more} characters too long (limit {ANSWER})" for answer, more in over.items() if more > 0),
    ]


def poll_of(job: Job) -> list[str]:
    """The answers of a poll on X or Threads."""
    given = answers(job.options)
    if wrong := problems(job.post_type, job.text, job.link, job.options):
        raise Rejected(wrong[0])
    if not job.text.strip() or job.files or not 2 <= len(given) <= ANSWERS:
        raise Rejected(f"a poll needs a question and 2 to {ANSWERS} answers, and it takes no files")
    return given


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
    problems=problems,
    types=(
        PostType(
            key="post",
            label="Post or thread",
            rule=MediaRule(max_count=4, image_mb=5, video_mb=512, min_seconds=0.5, max_seconds=140, min_aspect=1 / 3, max_aspect=3, image_format="keep"),
            max_text=LIMIT,
            note="A line with only --- starts the next part of a thread. The media goes to the first part. Only a single picture can have a description.",
        ),
        PostType(
            key="poll",
            label="Poll",
            rule=MediaRule(max_count=0),
            max_text=LIMIT,
            needs_text=True,
            alt_text="",
            note="The text is the question. X is changing its editor. Where it shows no boxes for the length, Castwerk can only post polls of 1 day by itself.",
            options=(answers_of(ANSWERS, ANSWER, count=length), Option("duration", "Open for", kind="select", default=DAY, choices=LENGTHS)),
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
    poll = poll_of(job) if job.post_type == "poll" else []
    if poll and job.option("duration", DAY) not in dict(LENGTHS):
        raise Rejected("X has no polls of this length")
    async with tab(job, "https://x.com/compose/post") as web:
        await _open(web)
        for number, part in enumerate(parts):
            if number:
                await web.click("add_part")
            await web.fill("text", part, n=str(number), position=str(number + 1))
            if number == 0 and job.files:
                await _attach(web, job)
        written, _ = await read_poll(web) if poll else ("", [])
        if poll:
            await _add_poll(web, poll, int(job.option("duration", DAY)))
        button = await web.enabled("send", job.patience)
        await button.click(trial=True)  # find out now whether something covers the button, not after commit()
        await _stop_if_refused(web)
        if (there := await web.locate("attachment").count()) < len(job.files):
            raise DriverError(f"X kept only {there} of {len(job.files)} files")
        warnings = await _check_poll(web, job, written, poll) if poll else []
        replies, cards, asked = listen(web.page, CREATE), listen(web.page, CARD), _requests(web.page)
        old = {*await _every(web, "toast", "innerText"), *await _every(web, "sent", "href")}
        job.commit(warnings)
        await button.click()
        return await (_poll_confirmed(web, replies, cards, asked, old, poll) if poll else _confirmed(web, replies, len(parts), old))


async def _open(web: Web) -> None:
    """The address does not always open the editor. Then the button on the page does."""
    if not await web.seen("text", OPEN_SECONDS, n="0", position="1"):
        await web.click_if("compose")
        await web.find("text", 20, n="0", position="1")


async def read_poll(web: Web) -> tuple[str, list[str]]:
    """The text and the answers that the editor of X or Threads holds right now."""
    text = await (await web.find("text", 10, n="0", position="1")).evaluate("e => e.isContentEditable ? e.innerText : e.value")
    fields = [web.locate("poll_choice", n=str(number)).filter(visible=True).first for number in range(1, ANSWERS + 1)]
    values = [await field.input_value() for field in fields if await field.count()]
    return " ".join(text.split()), [value for value in values if value]


async def poll_arrived(web: Web, written: str, given: list[str]) -> None:
    """Adding a poll draws the editor anew, so nothing is sent before everything was read back."""
    text, shown = await read_poll(web)
    if text != written:
        raise PageChanged("the text changed when the poll was added", hint=f"The editor shows: {text[:100] or 'nothing'}")
    if shown != given:
        raise PageChanged("the editor did not take the answers of the poll", hint=f"It shows: {', '.join(shown) or 'none'}")


async def _add_poll(web: Web, given: list[str], minutes: int) -> None:
    await _press(web, "poll_button")
    for number, answer in enumerate(given, start=1):
        if number > 2 and not await web.seen("poll_choice", 1, n=str(number)):  # one of the editors is said to show all four at once
            await _press(web, "poll_add")
        await (await web.find("poll_choice", 10, n=str(number))).fill(answer)
    if await web.first_of(["poll_days", "poll_end"], 5) == "poll_days":
        await _set_length(web, minutes)


async def _press(web: Web, name: str) -> None:
    """An invisible layer for dropped files was seen to cover the small buttons of the editor. The button itself still works."""
    button = await web.find(name, 10)
    try:
        await button.click(timeout=4000)
    except PlaywrightTimeout:
        await button.evaluate("e => e.click()")


async def _set_length(web: Web, minutes: int) -> None:
    """The days come first, because X locks the other two boxes at 7 days. It may also change one box after another was set."""
    wanted = {"poll_days": minutes // 1440, "poll_hours": minutes % 1440 // 60, "poll_minutes": minutes % 60}
    for _ in range(3):
        for name, value in wanted.items():
            box = await web.find(name, 5)
            if await box.input_value() != str(value):
                await box.select_option(str(value), timeout=5000)
        await web.page.wait_for_timeout(300)
        if await _length_shown(web) == minutes:
            return


async def _length_shown(web: Web) -> int:
    """In minutes, or 0 when the page does not say it in a known way. One source saw a button like “Ends in 24h” instead of the three boxes."""
    if await web.locate("poll_days").filter(visible=True).count():
        boxes = [await (await web.find(name, 5)).input_value() for name in ("poll_days", "poll_hours", "poll_minutes")]
        return sum(int(value) * size for value, size in zip(boxes, UNITS.values(), strict=True)) if all(map(str.isdigit, boxes)) else 0
    label = " ".join(await web.locate("poll_end").filter(visible=True).all_inner_texts())
    return sum(int(number) * UNITS[unit] for number, unit in re.findall(r"(\d+) ?([dhm])\b", label))


async def _check_poll(web: Web, job: Job, written: str, given: list[str]) -> list[str]:
    """Returns what the user has to do before pressing the button."""
    await poll_arrived(web, written, given)
    wanted = job.option("duration", DAY)
    if await _length_shown(web) == int(wanted):
        return []
    name = dict(LENGTHS)[wanted]
    if job.mode == "auto" or job.mode == "rehearse" and job.option("mode") == "auto":
        raise PageChanged(
            f"Castwerk cannot set the poll to {name} in the editor that X shows",
            hint="Choose “I press the button” and set the length yourself" + (", or let the poll run for 1 day." if wanted != DAY else "."),
        )
    return [f"Castwerk could not set the length of the poll. Set it to {name} yourself before you press the button."]


def _requests(page: Page) -> list[str]:
    """Collects from now on what the page sends to create the post."""
    found: list[str] = []
    page.on("request", lambda request: found.append(request.post_data or "") if request.method == "POST" and CREATE.search(request.url) else None)
    return found


async def _poll_confirmed(web: Web, replies: list[dict], cards: list[dict], asked: list[str], old: set[str], given: list[str]) -> Result:
    try:
        result = await _confirmed(web, replies, 1, old)
    except RuntimeError as error:
        said = _errors(cards[-1]) if cards else ""
        if not said or asked:
            raise
        if REFUSED.search(said):  # and the page never went on to the post itself
            raise Rejected(f"X answered: {said}") from error
        raise RuntimeError(f"X did not confirm the post. About the poll it says: {said}") from error
    if not _has_poll(replies, asked, len(given)):
        result.warnings.append("The post is online, but X did not confirm that the poll is in it. Have a look.")
    return result


def _has_poll(replies: list[dict], asked: list[str], count: int) -> bool:
    """The answer of X names the card of the poll. If it does not, the request tells whether the poll went along."""
    names = " ".join(str(_dig(_post(reply), "card", "legacy").get("name")) for reply in replies)
    if found := re.search(r"\bpoll(\d)choice", names):
        return int(found[1]) == count
    return any(re.search(r'"card_uri":\s*"card:', body) for body in asked)


async def _confirmed(web: Web, replies: list[dict], parts: int, old: set[str]) -> Result:
    """Every part of a thread has its own request. The answer tells more than the page, and is 200 for a refusal too."""
    online: list[str] = []
    said, sent, read = "", 0.0, 0
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        while read < len(replies):
            reply = replies[read]
            read += 1
            if url := _address(reply):
                online.append(url)
                end = time.monotonic() + WAIT  # a long thread takes its time
                continue
            said = _errors(reply) or said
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
    post = _post(body)
    if not post.get("rest_id"):
        return ""
    user = _dig(post, "core", "user_results", "result")
    name = _dig(user, "core").get("screen_name") or _dig(user, "legacy").get("screen_name") or "i"  # X forwards /i/ to the right name
    return f"https://x.com/{name}/status/{post['rest_id']}"


def _post(body: dict) -> dict:
    data = body.get("data") or {}
    post = _dig(data, "create_tweet", "tweet_results", "result") or _dig(data, "notetweet_create", "tweet_results", "result")
    return post.get("tweet") or post  # one level deeper when X limits who may see it


def _dig(value: dict, *keys: str) -> dict:
    for key in keys:
        value = value.get(key)
        if not isinstance(value, dict):
            return {}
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
