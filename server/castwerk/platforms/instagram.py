"""Instagram: posts, carousels and reels through the website, stories through the interface of the app.

Stories with link and poll stickers and highlights do not go through the website. For these, the library instagrapi talks
to Instagram like the phone app does. It gets the session of the browser profile, so there is only one sign-in.
"""

from __future__ import annotations

import asyncio
import re
import tempfile
from contextlib import suppress
from pathlib import Path

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator

from ..media import MediaRule, thumbnail
from ..web import Web, tab
from ._meta import Answers, close_popups, confirmed, created_media, signed_in, typed
from ._page import length
from .base import (
    Driver,
    DriverError,
    File,
    Job,
    NeedsHuman,
    NeedsLogin,
    Option,
    PageChanged,
    Platform,
    PostType,
    Rejected,
    Result,
    answers,
    left_out,
)

HOME = "https://www.instagram.com/"
CREATED = re.compile(r"instagram\.com/api/v1/(media|web/create)/configure")
LIMIT, HASHTAGS, ALT = 2200, 5, 1000  # 30 hashtags until December 2025
WAIT = 240  # seconds for the answer to a sent post, a video gets more
# Of a poll sticker. Instagram names no limits, so the lengths are our own cautious choice.
QUESTION, ANSWERS, ANSWER = 80, 4, 24
# Where stickers go, as parts of the screen. The link sits in the middle by itself, together with a poll it moves up.
POLL_PLACE = {"x": 0.5, "y": 0.63, "width": 0.7, "height": 0.3}
LINK_ABOVE_POLL = {"y": 0.26}
LOOKS, PAUSE = 4, 5  # how often to look for the poll in the story, and the seconds before each time

EXTRAS = (
    Option("comment", "First comment", kind="textarea", max_length=2200, help="Posted right after the post, for example for hashtags."),
    Option("threads", "Also share on Threads", kind="switch", default=False, help="Leave it off if you also post to Threads with Castwerk."),
    Option("ai_label", "Label as made with AI", kind="switch", default=False),
)


def measure(_post_type: str, text: str, _link: str, _options: dict) -> int:
    return length(typed(text))


def poll_of(options: dict) -> tuple[str, list[str]]:
    """The question and the answers of the poll sticker. Without them a story has none."""
    return " ".join(str(options.get("question") or "").split()), answers(options)


def problems(post_type: str, text: str, _link: str, options: dict) -> list[str]:
    if post_type == "story":
        question, given = poll_of(options)
        if question and not given:
            return ["the poll sticker has a question, but no answers"]
        return ["the poll sticker has answers, but no question"] if given and not question else []
    counts = {"the text": text, "the first comment": str(options.get("comment") or "")}
    counts = {name: len(re.findall(r"#\w", words)) for name, words in counts.items()}
    return [f"Instagram takes at most {HASHTAGS} hashtags, {name} has {count}" for name, count in counts.items() if count > HASHTAGS]


PLATFORM = Platform(
    key="instagram",
    name="Instagram",
    color="#e1306c",
    method="browser",
    login_url="https://www.instagram.com/accounts/login/?hl=en",
    login_cookies=(("instagram.com", "sessionid"),),
    risk="medium",
    risk_note=(
        "Instagram's terms forbid automated access without permission. A few posts a day on your own account rarely"
        " cause trouble, but Instagram can sign you out, ask you to confirm your identity or limit the account."
    ),
    daily_limit=8,
    min_gap_minutes=15,
    text_length=length,
    measure=measure,
    problems=problems,
    types=(
        PostType(
            key="post",
            label="Photo or video",
            rule=MediaRule(min_count=1, max_count=1, min_aspect=4 / 5, max_aspect=1.91, max_width=1440, video_mb=300, min_seconds=3, max_seconds=900),
            max_text=LIMIT,
            options=EXTRAS,
            note="Instagram shows every video as a reel. For a vertical video choose “Reel”, so that it keeps its shape.",
        ),
        PostType(
            key="carousel",
            label="Carousel",
            rule=MediaRule(min_count=2, max_count=10, min_aspect=4 / 5, max_aspect=1.91, max_width=1440, video_mb=300, min_seconds=3, max_seconds=60),
            max_text=LIMIT,
            options=EXTRAS,
            note="Instagram crops all files to the shape of the first one.",
        ),
        PostType(
            key="reel",
            label="Reel",
            rule=MediaRule(
                kinds=("video",), min_count=1, max_count=1, min_aspect=9 / 16, max_aspect=9 / 16, target_aspect=9 / 16,
                max_width=1080, video_mb=300, min_seconds=3, max_seconds=900, still_seconds=8,
            ),
            max_text=LIMIT,
            options=EXTRAS,
            alt_text="",
        ),
        PostType(
            key="story",
            label="Story",
            rule=MediaRule(
                min_count=1, max_count=1, min_aspect=9 / 16, max_aspect=9 / 16, target_aspect=9 / 16,
                max_width=1080, video_mb=100, min_seconds=3, max_seconds=60,
            ),
            options=(
                Option("link", "Link sticker", help="Full address with https://, shown as a sticker that people can tap. Empty = the link of the post."),
                Option("highlight", "Add to highlight", max_length=16, help="Name of the highlight. It is created when it does not exist."),
                Option("question", "Question of a poll sticker", max_length=QUESTION, help="A story without a poll has neither a question nor answers."),
                Option(
                    "answers", "Answers", kind="answers", min_items=2, max_items=ANSWERS, max_length=ANSWER,
                    help="For the poll sticker. Instagram names no limit for the length, so Castwerk uses a cautious one.",
                ),
            ),
            alt_text="",
            method="token",  # there is no page to hand over, so the editor offers no assist mode
            default_mode="auto",
            note=(
                "Higher risk: for stories Castwerk does not use the website, but the interface of the phone app through the unofficial"
                " library instagrapi. Instagram may ask you to confirm the sign-in in the app. Stories cannot be handed over to you:"
                " they are always sent automatically. Look at your first story with a poll in the app: how the sticker looks is not"
                " tested, and neither are polls with three or four answers, on a video, or together with a link."
            ),
        ),
    ),
)


async def publish(job: Job) -> Result:
    if wrong := problems(job.post_type, job.text, job.link, job.options):
        raise Rejected(wrong[0])
    if job.post_type == "story":
        return await _story(job)
    text = typed(job.text)
    if length(text) > LIMIT:
        raise Rejected("the text is too long for Instagram")
    async with tab(job, f"{HOME}?hl=en") as web:
        await signed_in(web, "create")
        await close_popups(web)
        await _open_editor(web)
        await web.upload("file", [file.path for file in job.files])
        await _keep_shape(web, job)
        for _ in range(5):  # crop, filters or cover: the number of steps differs
            if await web.first_of(["caption", "next"], 60) == "caption":
                break
            await (await web.enabled("next", job.patience, "upload_error")).click()
            await web.page.wait_for_timeout(1000)
        if text:
            await web.fill("caption", text)
        warnings = await _extras(web, job)
        button = await web.enabled("share", job.patience)
        answers = await Answers(web, lambda request: bool(CREATED.search(request.url))).start()
        job.commit(warnings)
        await button.click()
        # The website uploads videos only now, so this can take a while.
        seconds = job.patience if any(file.kind == "video" for file in job.files) else WAIT
        media = await confirmed(web, answers, lambda status, body: created_media("Instagram", status, body), "Instagram", seconds)
        if job.option("comment") and not await _comment(web, media, str(job.option("comment"))):
            warnings.append("The first comment could not be added.")
        kind = "reel" if len(job.files) == 1 and job.files[0].kind == "video" else "p"
        return Result(f"{HOME}{kind}/{media['code']}/" if media.get("code") else "", warnings)


async def _open_editor(web: Web) -> None:
    """The sidebar entry opens the editor directly or shows a small menu first."""
    for _ in range(2):
        await web.click("create")
        if await web.first_of(["dialog", "menu_post"], 8) == "menu_post":
            await web.click("menu_post")
        if await web.seen("dialog", 8):
            return
    await web.find("dialog", 1)


async def _keep_shape(web: Web, job: Job) -> None:
    """Without this, Instagram cuts everything to a square. The files already have an accepted shape."""
    if await web.first_of(["crop_menu", "upload_error"], 180) == "upload_error":
        raise Rejected(f"Instagram cannot use this file: {(await web.locate('upload_error').first.inner_text()).strip()[:200]}")
    await web.click("crop_menu")
    if not await web.click_if("crop_original", 5) and not (job.post_type == "reel" and await web.click_if("crop_portrait", 3)):
        raise PageChanged("could not choose the original shape, Instagram would cut the picture to a square")
    await web.page.wait_for_timeout(600)


async def _extras(web: Web, job: Job) -> list[str]:
    warnings = []
    alts = [" ".join(file.alt.split()) for file in job.files if file.kind == "image"]  # the field has one line
    if any(alts) and not await _describe(web, alts):
        warnings.append("The image descriptions could not be added.")
    elif any(len(alt) > ALT for alt in alts):
        warnings.append(f"Instagram takes {ALT} characters per description, so a longer one was cut.")
    wanted = {"threads_switch": bool(job.option("threads", False)), "ai_label_switch": bool(job.option("ai_label", False))}
    works, mentioned = await _switches(web, wanted)
    if not works.get("threads_switch"):
        if wanted["threads_switch"]:
            warnings.append("“Also share on Threads” could not be switched on.")
        elif mentioned or "threads_switch" in works:
            raise PageChanged("could not make sure that this post stays off Threads", hint="The form mentions Threads, but the switch was not found or did not react.")
        else:
            job.log("Instagram shows no switch for Threads here, so there is nothing that could share the post")
    if not works.get("ai_label_switch"):
        if wanted["ai_label_switch"]:
            raise PageChanged("the AI label could not be switched on")
        if "ai_label_switch" in works:
            warnings.append("The AI label could not be switched off.")
    if left_out(job.text, job.link):
        warnings.append("Instagram has no links in captions, so the link was left out.")
    if job.mode == "assist" and job.option("comment"):
        job.log("Please add the first comment yourself after posting", "warning")
    return warnings


async def _describe(web: Web, alts: list[str]) -> bool:
    fields = web.locate("alt_input").filter(visible=True)
    try:
        for _ in range(2):  # the accordion often ignores the first click
            if await fields.count() or not await web.click_if("alt_menu", 3):
                break
            await web.page.wait_for_timeout(800)
        if await fields.count() != len(alts):
            return False
        for index, alt in enumerate(alts):
            await fields.nth(index).fill(alt[:ALT], timeout=5000)
        return [await field.input_value() for field in await fields.all()] == [alt[:ALT] for alt in alts]
    except PlaywrightError:
        return False


async def _switches(web: Web, wanted: dict[str, bool]) -> tuple[dict[str, bool], bool]:
    """Bring switches into the wanted position, also those in closed sections of the form.

    Returns for every switch that exists whether it worked, and whether anything on the form is about Threads.
    """
    works, mentioned = {}, False
    sections = web.locate("section").filter(visible=True)
    for number in range(-1, await sections.count()):
        if number >= 0 and works.keys() != wanted.keys():
            await _open_section(web, sections.nth(number))
        for name in wanted.keys() - works.keys():
            if await web.locate(name).count():
                works[name] = await _switch(web, name, wanted[name])
        mentioned = mentioned or bool(await web.locate("threads_row").filter(visible=True).count())
    for name in works:  # opening a section must not have changed what was set before
        if await web.locate(name).count():
            works[name] = await _switch(web, name, wanted[name])
    return works, mentioned


async def _open_section(web: Web, section: Locator) -> None:
    async def size() -> int:
        return len("".join(await web.locate("form").all_inner_texts()))

    with suppress(PlaywrightError):
        before = await size()
        for _ in range(2):  # it often ignores the first click, or it was open already
            await section.click(timeout=5000)
            await web.page.wait_for_timeout(500)
            if await size() > before:
                return


async def _switch(web: Web, name: str, wanted: bool) -> bool:
    """Bring a switch into the wanted position. False when that did not work, or when it is not clear which one to switch on."""
    state = "e => e.checked ?? e.getAttribute('aria-checked') === 'true'"
    try:
        switches = await web.locate(name).all()
        if wanted and len(switches) > 1:
            return False
        for switch in switches:
            if await switch.evaluate(state) != wanted:
                await switch.evaluate("e => e.click()")
                await web.page.wait_for_timeout(500)
        return all([await switch.evaluate(state) == wanted for switch in switches])
    except PlaywrightError:
        return False


async def _comment(web: Web, media: dict, text: str) -> bool:
    """Send the same request as the comment field of the website. The id is the public app id of instagram.com."""
    number = str(media.get("pk") or media.get("id") or "").split("_")[0]
    if not number:
        return False
    try:
        return await web.page.evaluate(
            """async ([number, text]) => {
                const token = (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || '';
                const reply = await fetch(`/api/v1/web/comments/${number}/add/`, {
                    method: 'POST', credentials: 'include', signal: AbortSignal.timeout(20000), body: new URLSearchParams({comment_text: text}),
                    headers: {'X-CSRFToken': token, 'X-IG-App-ID': '936619743392459'},
                });
                return reply.ok && (await reply.json()).status === 'ok';
            }""",
            [number, text],
        )
    except PlaywrightError:
        return False


# ---------------------------------------------------------------- stories

# Names of instagrapi's error classes. After these it is certain that Instagram published nothing.
SIGNED_OUT = {"LoginRequired", "ClientLoginRequired", "ClientUnauthorizedError"}
CHECK = {"ChallengeError", "CaptchaChallengeRequired", "TwoFactorRequired", "AccountSuspended"}
BLOCKED = {"FeedbackRequired", "PleaseWaitFewMinutes", "RateLimitError", "ClientThrottledError", "SentryBlock"}
NOT_UPLOADED = {"PhotoNotUpload", "VideoNotUpload"}
MAYBE_ONLINE = {"PhotoConfigureError", "VideoConfigureError"}  # subclasses of NOT_UPLOADED


async def _story(job: Job) -> Result:
    if job.mode == "assist":
        raise Rejected("a story has no page on which you could press the button", hint="Set this post to automatic.")
    file, highlight = job.files[0], str(job.option("highlight")).strip()
    polls = _polls(job.options)
    links = _links(job.link, LINK_ABOVE_POLL if polls else {})
    async with job.browsers.attached(job.account["id"]) as context:
        cookies = await context.cookies(HOME)
    session = next((cookie["value"] for cookie in cookies if cookie["name"] == "sessionid"), "")
    if not session:
        raise NeedsLogin("this account is signed out")
    memory = job.browsers.profile(job.account["id"]) / "instagrapi.json"
    with tempfile.TemporaryDirectory() as folder:
        cover = Path(folder) / "cover.jpg"
        if file.kind == "video":  # instagrapi would need another package for this, and leave the picture in the media library
            await thumbnail(file.path, cover, "video", 1.5)
        try:
            client = await asyncio.to_thread(_connect, session, memory)
            job.commit()
            story = await asyncio.to_thread(_send, client, file, cover, links, polls, memory)
        except Exception as error:
            known = _explain(error)
            if known is None:
                raise
            if not isinstance(known, Rejected):
                job.uncommit()
            raise known from error
    warnings = []
    if polls and (missing := await _missing(client, story.id, polls[0].options, bool(links))):
        warnings.append(f"The story is online, but {missing}. Please look at the story in the app.")
    if highlight:
        try:
            await asyncio.to_thread(_highlight, client, highlight, story.id)
        except Exception as error:
            reason = _explain(error) or error
            warnings.append(f"The story is online, but it could not be added to the highlight “{highlight}”: {str(reason)[:200]}")
    return Result(f"{HOME}stories/{story.user.username}/{story.pk}/", warnings)


def _library():
    try:
        import instagrapi
        import instagrapi.types
    except ImportError as error:
        raise Rejected("stories need the package instagrapi, which is not installed", hint="Use the container image, or run: pip install castwerk[instagram]") from error
    return instagrapi


def _links(address: str, place: dict) -> list:
    library = _library()
    if not address:
        return []
    try:
        return [library.types.StoryLink(webUri=address if "://" in address else f"https://{address}", **place)]
    except ValueError as error:
        raise Rejected("the address for the link sticker is not valid") from error


def _polls(options: dict) -> list:
    question, given = poll_of(options)
    if not given:
        return []
    different = len({answer.casefold() for answer in given}) == len(given)
    if not 2 <= len(given) <= ANSWERS or not different or length(question) > QUESTION or max(map(length, given)) > ANSWER:
        raise Rejected(f"a poll sticker takes a question of {QUESTION} characters and 2 to {ANSWERS} different answers of {ANSWER}")
    return [_library().types.StoryPoll(question=question, options=given, **POLL_PLACE)]


async def _missing(client, story_id: str, given: list[str], link: bool) -> str:
    """Ask Instagram for the story and say what it lacks. The one that the upload returns only repeats our own request."""
    found = "Castwerk could not check its poll"
    for _ in range(LOOKS):
        await asyncio.sleep(PAUSE)
        try:
            story = await asyncio.to_thread(client.story_info, story_id, use_cache=False)
        except Exception as error:
            if {kind.__name__ for kind in type(error).__mro__} & (SIGNED_OUT | CHECK | BLOCKED):
                break
            continue  # a new story appears with a delay, and a connection may break off
        if any(poll.id and [" ".join(str(answer).split()) for answer in poll.options] == given for poll in story.polls):
            if story.links or not link:
                return ""
            found = "its link could not be found in it"
        else:
            found = "its poll could not be found in it"
    return found


def _connect(session: str, memory: Path):
    """Continue as the same device as last time. A new device for every story would look like a stolen account."""
    client = _library().Client(with_challenge_flow=False, session_retry_total=0, delay_range=[1, 3])
    if memory.exists():
        with suppress(ValueError):  # a half-written file: start as a new device
            client.load_settings(memory)
    if client.sessionid != session:
        try:
            client.login_by_sessionid(session)
        except AssertionError as error:
            raise NeedsLogin("the session of this account cannot be used, please sign in again") from error
    _remember(client, memory)
    return client


def _remember(client, memory: Path) -> None:
    with suppress(OSError):
        memory.touch(mode=0o600)  # it holds the session
        client.dump_settings(memory)


def _send(client, file: File, cover: Path, links: list, polls: list, memory: Path):
    try:
        if file.kind == "video":
            return client.video_upload_to_story(file.path, thumbnail=cover, links=links, polls=polls)
        return client.photo_upload_to_story(file.path, links=links, polls=polls)
    finally:
        _remember(client, memory)


def _highlight(client, title: str, story_id: str) -> None:
    for highlight in client.user_highlights(client.user_id):
        if highlight.title.strip().casefold() == title.casefold():
            client.highlight_add_stories(highlight.pk, [story_id])
            return
    client.highlight_create(title, [story_id])


def _explain(error: Exception) -> DriverError | None:
    """Translate an error of instagrapi, or return None when the story may be online."""
    if isinstance(error, DriverError):
        return error
    names = {kind.__name__ for kind in type(error).__mro__}
    if names & SIGNED_OUT:
        return NeedsLogin("this account is signed out")
    if names & CHECK:
        return NeedsHuman("Instagram wants to check your account", hint="Open Instagram on your phone, confirm that it was you, then try again.")
    if names & BLOCKED:
        return Rejected(f"Instagram blocks stories for now: {str(error)[:200]}", hint="Wait a few hours before you try again.")
    if names & NOT_UPLOADED and not names & MAYBE_ONLINE:
        return DriverError("the file could not be uploaded to Instagram")
    return None


DRIVER = Driver(PLATFORM, publish)
