"""LinkedIn through the normal website.

LinkedIn has a free official interface, but it needs a developer app linked to a company page and a new sign-in every
60 days. The website needs neither. Its rules forbid automation, so this account type starts in assist mode.

What makes this page special: its buttons react to the click event itself and not reliably to a real mouse, hence
_press(). The button for media only exists while the editor is empty, so files, documents and polls come before the text.

In 2026 LinkedIn began to move accounts to a new composer: native <dialog> elements, links instead of buttons, words in an
inner element, and other names. Some accounts were seen with a mixture of both, so every step looks for either.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ..media import MediaError, MediaRule, probe
from ..web import BAD_FILE, Web, tab
from ._page import REFUSED, close_lists, length, letters, messages
from .base import (
    Driver,
    DriverError,
    Job,
    NeedsHuman,
    Option,
    PageChanged,
    Platform,
    PostType,
    Rejected,
    Result,
    answers,
    answers_of,
    left_out,
)

LIMIT, ALT = 3000, 1000
TITLE = 58  # of a document. The counter on the page ends there, the help pages of LinkedIn name no limit
QUESTION, ANSWERS, ANSWER = 140, 4, 30  # of a poll
DURATIONS = (("1", "1 day"), ("3", "3 days"), ("7", "1 week"), ("14", "2 weeks"))
NUMBERS = [1, 3, 1, 2]  # in the names of these durations, whatever the language
WAIT = 90  # seconds for the answer to a sent post, one with files gets more
OPEN = 30  # seconds for the editor to appear before the other address is tried
READ = 60  # seconds for LinkedIn to look at a document, plus the time for the upload
CARD = 30  # seconds until the composer shows the poll or the document, and for a new field in the poll
HOLD = 20  # seconds the page stays open behind a document or video
TRIES, PAUSE = 5, 4  # how often “Done” is pressed, and the seconds in between
BOX = "https://www.linkedin.com/preload/sharebox/"
COMPOSE = "https://www.linkedin.com/sharing/compose"  # the address of the new composer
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
# “My slides • 6 pages”, or “6 pages” in a line of its own. Any word will do, only the English one is known.
COUNT = re.compile(r"(?:^|[•·|])\s*(\d+)\s*[^\W\d_]+\s*$", re.M)
BEHIND = re.compile(r"\s*[•·|]?\s*(\d+)\s*[^\W\d_]+\s*")  # the same directly behind the title
# What LinkedIn says while it works on a file, or as advice.
WORKING = re.compile(r"upload|process|loading|prepar|hochgeladen|hochladen|verarbeit|geladen|vorbereit|alt(ernative|ernativ)?[ -]?text", re.I)
LOST = re.compile(r"unsuccessful|\bonly \d+ (of|out of) \d|\bnur \d+ von \d|verworfen|skipped|übersprungen", re.I)  # also next to such words
# From the text field to everything that belongs to the same post: its window, or without one the part of the page with its button.
COMPOSER = """xpath=(ancestor::*[self::dialog or @role='dialog'][1]
  | ancestor::*[.//button[@data-view-name='share-post' or contains(@class, 'share-actions__primary-action')]][1])[1]"""
# Each link with its own words, those of the message or window it stands in, and whether that is a message.
AROUND_LINK = """all => all.map(e => {
    let message = null;  // the parts of a message have classes with “toast” too, so take the whole, but not the list of all messages
    for (let box = e.parentElement; box; box = box.parentElement)
        if (box.matches('[role=alert], [class*="toast" i]') && box.querySelectorAll('a[href*="/feed/update/"]').length === 1) message = box;
    return [e.href.split('?')[0], e.innerText, (message || e.closest('dialog, [role=dialog]') || e).innerText, !!message];
})"""
# The words in a window without those in the editor, which may be the same.
BESIDES_THE_EDITOR = """e => {
  const read = e => e.nodeType === 3 ? e.data : e.nodeType !== 1 || e.isContentEditable || !e.checkVisibility() ? ''
    : e.querySelector('[contenteditable="true"]') ? [...e.childNodes].map(read).join('\\n') : e.innerText || '';
  return read(e);
}"""
RESTRICTED = re.compile(r"Post to (?!any ?one).+", re.I)


def confirms(toast: str) -> bool:
    return bool(POSTED.search(toast) and not NOT_YET.search(toast) and not PROBLEM.search(toast))


def final_text(text: str, link: str) -> str:
    """What is typed. Without the space after a hashtag or a name at the end of a line, the Enter key picks a suggestion
    from the list that opens there."""
    text = text.replace("\r\n", "\n").strip()
    if left_out(text, link):
        text = f"{text}\n\n{link}".strip()
    return close_lists(text)


def split(post_type: str, text: str, link: str, options: dict) -> tuple[str, str]:
    """The question of the poll and the text of the post. As long as the field for the question is empty, the text is the
    question, and only the link is left for the post."""
    if post_type != "poll":
        return "", final_text(text, link)
    if own := _line(options.get("question")):
        return own, final_text(text, link)
    return _line(text), final_text("", left_out(text, link))


def _line(value: object) -> str:
    return " ".join(str(value or "").split())


def measure(post_type: str, text: str, link: str, options: dict) -> int:
    return length(split(post_type, text, link, options)[1])


def problems(post_type: str, text: str, link: str, options: dict) -> list[str]:
    found = []
    try:
        company_name(options.get("company") or "")
    except Rejected as error:
        found.append(str(error))
    if post_type != "poll" or _line(options.get("question")):  # the length of a field of its own is checked for every platform
        return found
    question = split(post_type, text, link, options)[0]
    if not question:
        found.append("a poll needs a question: fill in the field for it, or write it as the text")
    elif (over := length(question) - QUESTION) > 0:
        found.append(
            f"the text is the question of the poll, because the field for the question is empty, and it is {over} characters too long"
            f" (limit {QUESTION}). Fill in the question, then the text stands above the poll"
        )
    return found


def page_counts(said: str, title: str) -> list[int]:
    """How many pages a document has, according to the words around it. A title such as “12 tips” is not meant."""
    return [int(number) for number in COUNT.findall(re.sub(rf"(?m)^\s*{re.escape(title)}\s*$", "", said))]


def pages_of(said: str, title: str) -> list[int]:
    """How many pages the document with this title has. The numbers of other cards and windows do not count."""
    lines, found = [_line(line) for line in said.split("\n") if line.strip()], []
    for number, line in enumerate(lines):
        if line.startswith(title):
            rest = [line[len(title) :].strip(), *lines[number + 1 : number + 3]]
            behind = next((part for part in rest if part.strip("•·| ")), "")
            found += [int(count[1]) for count in [BEHIND.fullmatch(behind)] if count]
    return found


def shows(said: str, parts: list[str]) -> bool:
    """Are these texts there, one after the other? Emoji may be pictures, so only letters and digits count."""
    said, at = letters(said), 0
    for part in map(letters, parts):
        if (at := said.find(part, at)) < 0:
            return False
        at += len(part)
    return True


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
        PostType(
            key="document",
            label="Document",
            rule=MediaRule(
                kinds=("image", "document"), min_count=1, max_count=20, max_width=1440, image_mb=8, alike=True, bind=True,
                document_mb=100, max_pages=300, mixed=False,
            ),
            max_text=LIMIT,
            alt_text="",
            options=(Option("title", "Title of the document", required=True, max_length=TITLE, help="LinkedIn shows it with the pages."),),
            note="One PDF, or up to 20 pictures that become its pages. People swipe through them and can download the PDF.",
        ),
        PostType(
            key="poll",
            label="Poll",
            rule=MediaRule(max_count=0),
            max_text=LIMIT,
            alt_text="",
            options=(
                Option("question", "Question", max_length=QUESTION, help="Empty: the text is the question."),
                answers_of(ANSWERS, ANSWER),
                Option("duration", "Open for", kind="select", default="7", choices=DURATIONS),
            ),
            note="The text stands above the poll. LinkedIn allows no questions about political opinions, health or other sensitive data.",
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
    if wrong := problems(job.post_type, job.text, job.link, job.options):
        raise Rejected(wrong[0])
    question, text = split(job.post_type, job.text, job.link, job.options)
    if length(text) > LIMIT:
        raise Rejected("with the link the text is too long for LinkedIn")
    video = any(file.kind == "video" for file in job.files)
    if video and len(job.files) > 1:
        raise Rejected("LinkedIn takes only one video per post")
    title = _line(job.title)
    pages = await _check_document(job, title) if job.post_type == "document" else 0
    if job.post_type == "poll":
        _check_poll(job, question)
    company = company_name(job.option("company"))
    address = f"https://www.linkedin.com/company/{company}/admin/page-posts/published/?share=true" if company else BOX
    warnings: list[str] = []
    there: Callable[[], Awaitable[bool]] | None = None
    async with tab(job, address) as web:
        await _open(web, company)
        if job.post_type == "poll":
            there = await _poll(web, job, question)
        elif job.post_type == "document":
            there = await _document(web, job, title, pages)
        elif job.files and not await _attach(web, job, warnings):
            await web.goto(address)
            await _open(web, company)
            await _attach(web, job, warnings, describe=False)
        if text:
            await _write(web, text)
            if "http" in text and (there or not job.files):
                await web.page.wait_for_timeout(4000)  # the preview card of a link takes a moment
        if there:  # still, now that the text has changed the composer
            await _present(there, web, job.post_type)
        await _audience(web, job, warnings, company)
        button = await web.enabled("send", job.patience)
        before = await _shown(web)
        if text and _bare(await web.locate("text").filter(visible=True).first.inner_text()) != _bare(text):
            raise PageChanged("the text is not in the composer any more", hint="Nothing was posted. Open the account and look at the composer.")
        job.commit(warnings)
        await button.evaluate("e => e.click()")
        url = await _posted(web, before, max(WAIT, job.patience) if video else WAIT + _transfer(job))
        if pages or video:
            # Another project saw planned posts lose their file, because the browser closed while LinkedIn was still sending it.
            with suppress(PlaywrightError):
                await web.page.wait_for_timeout(HOLD * 1000)
        return Result(url, warnings)


async def _check_document(job: Job, title: str) -> int:
    """Returns the number of pages."""
    if [file.kind for file in job.files] != ["document"]:
        raise Rejected("a document on LinkedIn is exactly one PDF")
    if not title or length(title) > TITLE:
        raise Rejected(f"a document on LinkedIn needs a title of at most {TITLE} characters")
    try:
        return (await probe(job.files[0].path))["pages"]
    except MediaError as error:
        raise Rejected(str(error)) from error


def _check_poll(job: Job, question: str) -> None:
    given = answers(job.options)
    if length(question) > QUESTION or not 2 <= len(given) <= ANSWERS or max(map(length, given)) > ANSWER:
        raise Rejected(f"a poll on LinkedIn takes a question of {QUESTION} characters and 2 to {ANSWERS} answers of {ANSWER}")
    if job.files:
        raise Rejected("a poll on LinkedIn takes no files")
    if str(job.option("duration", "7")) not in dict(DURATIONS):
        raise Rejected(f"a poll on LinkedIn is open for {', '.join(name for _, name in DURATIONS)}")


def _transfer(job: Job) -> float:
    """Seconds that the files need on a slow line of 1 Mbit/s."""
    return sum(file.path.stat().st_size for file in job.files) / 125_000


async def _open(web: Web, company: str) -> None:
    _no_check(web)
    await web.click_if("cookies")
    if company:
        if "/admin" not in web.page.url:
            raise Rejected(f"this LinkedIn account does not manage the page {company}")
        if not await web.seen("text", 12):
            if not await web.seen("start_post", 3) and await web.seen("create"):
                await _press(web, "create")  # some pages keep “Start a post” in the window behind it
            await _press(web, "start_post")
    elif not await web.seen("text", OPEN):
        await web.goto(COMPOSE)
        _no_check(web)
        if not await web.seen("text", OPEN) and await web.seen("start_post"):
            await _press(web, "start_post")
    await web.find("text", 40)


def _no_check(web: Web) -> None:
    if CHECK.search(web.page.url):
        raise NeedsHuman("LinkedIn asks for a security check")


async def _reveal(web: Web, name: str, what: str) -> None:
    """Some entries of the composer are only there after a click on “More” or the plus."""
    if await web.seen(name, 3):
        return
    if await web.seen("more_types", 10):
        await _press(web, "more_types")
    if not await web.seen(name, 10):
        raise PageChanged(
            f"LinkedIn offers no button for {what} in the composer",
            hint="Open the account and look behind the plus or “More”. Not every account has every type of post, and an unfinished draft hides the buttons.",
        )


async def _hand_over(web: Web, button: str, field: str, paths: list[Path]) -> None:
    """Give files to the window that the button opens, or to the field that it puts on the page."""
    try:
        async with web.page.expect_file_chooser(timeout=10_000) as waiting:
            await _press(web, button)
        chooser = await waiting.value
    except PlaywrightTimeout:
        await web.upload(field, paths)
    else:
        await chooser.set_files(paths)


async def _taken(web: Web, following: Locator, seconds: float) -> bool:
    """Wait until LinkedIn has accepted the file and shows what comes next."""
    now = asyncio.get_running_loop().time
    end = now() + seconds
    while now() < end:
        if crashed := await web.seen("crashed"):
            await web.page.wait_for_timeout(1000)  # the reason may follow a moment later
        await _stop_if_refused(web)
        if crashed:
            raise DriverError("LinkedIn stopped with an error while it read the file")
        if await following.count():
            return True
        await web.page.wait_for_timeout(400)
    await _stop_if_refused(web, unknown=True)  # its words are the best explanation
    return False


async def _stop_if_refused(web: Web, unknown: bool = False) -> None:
    """Stop at what LinkedIn says about a file that it does not take. With ``unknown`` also at words that nobody has seen yet."""
    await web.stop_if_a_file_failed("upload_error")
    if said := " ".join(text for text in await messages(web, "upload_error") if LOST.search(text) or unknown and not WORKING.search(text)):
        raise (Rejected if BAD_FILE.search(said) else DriverError)(f"LinkedIn says about the file: {said}")


def _window(web: Web) -> Locator:
    """The window with “Done”. Others, such as the one for private messages, may be open in front of it or behind it."""
    return web.locate("done").filter(visible=True).last.locator("xpath=ancestor::*[self::dialog or @role='dialog'][1]")


def _composer(web: Web) -> Locator:
    return web.locate("text").filter(visible=True).first.locator(COMPOSER)


async def _attach(web: Web, job: Job, warnings: list[str], describe: bool = True) -> bool:
    """Returns False when LinkedIn's dialog for descriptions crashed and took the draft with it."""
    await _reveal(web, "add_media", "pictures and videos")
    await _hand_over(web, "add_media", "file", [file.path for file in job.files])
    await _taken(web, web.locate("media_next").filter(visible=True), 300)
    await web.enabled("media_next", job.patience, "upload_error")
    # One file is there now, or this button would not work. Of several ones, LinkedIn may have left one out.
    await _stop_if_refused(web, unknown=len(job.files) > 1)
    alts = [file.alt for file in job.files if file.alt and file.kind == "image"]
    if describe and alts and len(job.files) == 1:
        if not await _describe(web, alts[0], warnings):
            return False
    elif describe and alts:
        warnings.append("Descriptions for several images are not supported on LinkedIn yet.")
    await _press(web, "media_next")
    await web.find("text", 60)
    return True


async def _document(web: Web, job: Job, title: str, pages: int) -> Callable[[], Awaitable[bool]]:
    """Attach the PDF. Returns how to recognize it in the composer."""
    paths, others = [job.files[0].path], _lines(await _around(_composer(web)), title)
    await _reveal(web, "document_entry", "documents")
    await _press(web, "document_entry")
    if await web.seen("document_pick", CARD):
        await _hand_over(web, "document_pick", "document_file", paths)
    else:
        await web.upload("document_file", paths)
    field = web.locate("document_title", _window(web)).filter(visible=True).first
    if not await _taken(web, field, READ + _transfer(job)):
        await _changed(web, "LinkedIn did not ask for the title of the document", "Nothing was posted. The upload may be stuck, or the page has changed.")
    await field.fill(title)  # first of all: without a title “Done” stays disabled forever
    await web.enabled("done", job.patience, "upload_error")
    counted = await _counted(_window(web), "", pages, READ + _transfer(job))  # “Done” can be enabled while pages are still missing
    if await field.input_value() != title:
        raise PageChanged("LinkedIn did not take the title of the document as it is", hint="Try a shorter one.")
    await _finish(web, job, field)
    with_number = await _counted(_composer(web), title, pages, CARD)
    if not with_number and not counted:
        raise PageChanged("LinkedIn does not show how many pages it took, so the document could not be checked")

    async def there() -> bool:
        said = await _around(_composer(web))
        if with_number:
            return pages in pages_of(said, title)
        # Only the title is there. The card of a link may have the same one, so next to a link the card of the document itself has to be found.
        return _lines(said, title) > others and (not job.link and "http" not in job.text or await web.seen("document_card"))

    return there


def _lines(said: str, wanted: str) -> int:
    """How often this stands in a line of its own."""
    return [_line(line) for line in said.split("\n")].count(wanted)


async def _counted(window: Locator, title: str, pages: int, seconds: float) -> bool:
    """Wait until LinkedIn shows the right number of pages. False: it shows no number at all."""
    now = asyncio.get_running_loop().time
    end, found = now() + seconds, []
    while now() < end:
        said = await _around(window)
        found = pages_of(said, title) if title else page_counts(said, "")
        if pages in found:
            return True
        await asyncio.sleep(0.5)
    if found:
        raise PageChanged(f"LinkedIn shows {found[-1]} pages, but the document has {pages}")
    return False


async def _poll(web: Web, job: Job, question: str) -> Callable[[], Awaitable[bool]]:
    """Fill in the poll. Returns how to recognize it in the composer."""
    wanted = [question, *answers(job.options)]
    await _reveal(web, "poll_entry", "polls")
    await _press(web, "poll_entry")
    fields = web.locate("poll_fields", _window(web)).filter(visible=True)  # the question, then the answers
    await _grown(web, fields, 3)
    while (there := await fields.count()) < len(wanted):
        if await web.seen("poll_add", 2):
            await _press(web, "poll_add")
        elif await (following := web.locate("poll_next_button", fields.last).first).count():
            await following.evaluate("e => e.click()")
        await _grown(web, fields, there + 1)
    for number, value in enumerate(wanted):
        await fields.nth(number).fill(value)
    await _set_duration(web, [value for value, _ in DURATIONS].index(str(job.option("duration", "7"))))
    taken = [_line(value) for value in await fields.evaluate_all("all => all.map(e => e.value)")]
    if taken[: len(wanted)] != wanted or any(taken[len(wanted) :]):
        raise PageChanged("LinkedIn did not take the question and the answers of the poll as they are")
    await _finish(web, job, fields.first)

    async def there() -> bool:
        return shows(await _around(_composer(web)), wanted)

    await _present(there, web, "poll")
    return there


async def _grown(web: Web, fields: Locator, count: int) -> None:
    try:
        await fields.nth(count - 1).wait_for(state="visible", timeout=CARD * 1000)
    except PlaywrightTimeout:
        raise PageChanged(f"the poll on LinkedIn has {await fields.count()} fields instead of {count}") from None


async def _set_duration(web: Web, place: int) -> None:
    """Choose by the place in the list, because the names are only known in English. The numbers in them prove the order."""
    box = web.locate("poll_duration", _window(web)).filter(visible=True).first
    try:
        await box.wait_for(timeout=CARD * 1000)
    except PlaywrightTimeout:
        await _changed(web, "LinkedIn shows no field for the duration of the poll", "Nothing was posted.")
    native = await box.evaluate("e => e.tagName === 'SELECT'")
    if not native:
        await box.evaluate("e => e.click()")
        await web.find("poll_choice", 10)
    choices = box.locator("option") if native else web.locate("poll_choice").filter(visible=True)
    names = [_line(name) for name in await choices.all_inner_texts()]
    if [int(number) for name in names for number in re.findall(r"\d+", name)] != NUMBERS or len(names) != len(NUMBERS):
        raise PageChanged(f"LinkedIn offers other durations for a poll than expected: {', '.join(names)[:200]}")
    if native:
        await box.select_option(index=place)
    else:
        await choices.nth(place).evaluate("e => e.click()")
    await web.page.wait_for_timeout(500)
    chosen = await box.evaluate("e => e.tagName === 'SELECT' ? e.selectedOptions[0].text : e.value || e.innerText")
    if [name for name in names if name in _line(chosen)] != [names[place]]:
        raise PageChanged("the duration of the poll could not be set")


async def _finish(web: Web, job: Job, place: Locator) -> None:
    """Press “Done” until its window is gone. LinkedIn loses a click now and then, and nothing is public yet.

    ``place`` is a field in that window. The page may draw it anew, and it cannot be found while “Done” is hidden, so the
    window only counts as closed when neither the field from before nor a new one is there.
    """
    now = asyncio.get_running_loop().time
    end, tries, there, field = now() + job.patience, 0, now(), await place.element_handle()
    while await field.is_visible() or await place.count():
        if await place.count():
            field = await place.element_handle()
        if not await web.seen("done", 3):
            if now() > there + READ + _transfer(job):
                await _changed(web, f"“Done” is gone, but the window for the {job.post_type} is still open", "Nothing was posted.")
            continue
        there = now()
        try:
            button = await web.enabled("done", 3, "upload_error" if job.files else "")
        except PageChanged:  # LinkedIn is busy, or the window has just closed
            if now() > end:
                raise
            continue
        if tries == TRIES:
            raise PageChanged(f"“Done” does not close the window for the {job.post_type}")
        tries += 1
        await button.evaluate("e => e.click()")
        with suppress(PlaywrightError):
            await field.wait_for_element_state("hidden", timeout=PAUSE * 1000)
    await web.find("text", 60)


async def _changed(web: Web, message: str, hint: str) -> None:
    error = PageChanged(message, hint=hint)
    await web.explain(error)  # signed out, or a check: these have errors of their own
    raise error


async def _around(window: Locator) -> str:
    """What a window says, except for the text in the editor. A preview may be a frame of its own."""
    try:
        said = [await window.evaluate(BESIDES_THE_EDITOR, timeout=2000)]
        for handle in await window.locator("iframe").element_handles():
            if frame := await handle.content_frame():
                said.append(await frame.locator("body").inner_text(timeout=2000))
        return "\n".join(said)
    except PlaywrightError:  # the page is just changing
        return ""


async def _present(there: Callable[[], Awaitable[bool]], web: Web, what: str) -> None:
    end = asyncio.get_running_loop().time() + CARD
    while not await there():
        if asyncio.get_running_loop().time() > end:
            raise PageChanged(f"the composer does not show the whole {what}", hint="Nothing was posted. Open the account and look at the composer.")
        await web.page.wait_for_timeout(500)


async def _audience(web: Web, job: Job, warnings: list[str], company: str) -> None:
    """Who will see the post is preset by LinkedIn, and that is not everyone on every account."""
    if await web.seen("audience"):
        name, words = await web.locate("audience").filter(visible=True).first.evaluate("e => [e.innerText, e.ariaLabel || '']")
        if company and name.strip():  # the address decides about the author. Only the user knows the name of the page
            job.log(f"LinkedIn posts this as “{_line(name.strip().splitlines()[0])}”")
        label = f"{words}\n{name}"
        if found := RESTRICTED.search(label):
            warnings.append(f"LinkedIn says “{found[0].strip()}”, so not everyone can see this post. You can change that in the composer on LinkedIn.")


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
    editor = await (await web.find("text", 40)).element_handle()  # the same one until the end, whatever else appears on the page
    await editor.evaluate("e => e.focus()")
    await web.page.wait_for_timeout(300)
    if not await editor.evaluate("e => e.isConnected && e.contains(document.activeElement)"):  # the keys would go somewhere else
        raise PageChanged("the text field of LinkedIn does not take the cursor", hint="Nothing was posted. Something may cover the composer.")
    await web.page.keyboard.press("ControlOrMeta+a")
    await web.page.keyboard.press("Delete")
    for number, line in enumerate(text.split("\n")):
        if number:
            await web.page.keyboard.press("Enter")
        if line:
            await web.page.keyboard.insert_text(line)
    await web.page.wait_for_timeout(500)
    if _bare(await editor.inner_text()) != _bare(text):
        raise PageChanged("the text did not arrive in the editor")


def _bare(text: str) -> str:
    return "".join(text.split())


async def _press(web: Web, name: str, seconds: float = 20) -> None:
    await (await web.find(name, seconds)).evaluate("e => e.click()")


async def _shown(web: Web) -> list[Counter]:
    """The links to the new post, the messages and the crashes on the page. LinkedIn also reports what happens to other
    posts, so a link counts only with good news around it, or as “View post” in a message that says hardly anything else."""

    def ours(name: str, words: str, message: bool) -> bool:
        rest = _line(words).replace(_line(name), "", 1)
        short = message and _line(name).casefold() == "view post" and len(rest.split()) <= 2
        return confirms(words) or short and not NOT_YET.search(rest) and not PROBLEM.search(rest)

    found = await web.locate("sent").filter(visible=True).evaluate_all(AROUND_LINK)
    links = [link for link, name, words, message in found if ours(name, words, message)]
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
