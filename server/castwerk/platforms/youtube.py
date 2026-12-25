"""YouTube through its own websites: YouTube Studio for videos and Shorts, the Posts tab for community posts and polls.

Selectors come from Vespera, social-auto-upload and the publisher notes of Khasky (all MIT licensed).
Those of the poll come from the notes of CodeMonkey-Mike. That project has no licence, so only the names were taken.
"""

from __future__ import annotations

import json
import re
import time
from contextlib import suppress

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ..media import MediaRule
from ..web import Web, tab
from ._page import REFUSED, close_lists, length, letters, listen, messages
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

UPLOAD = "https://www.youtube.com/upload"
CHANNEL = re.compile(r"/channel/(UC[\w-]+)")
VIDEO_ID = re.compile(r"(?:youtu\.be/|/shorts/|/video/|[?&]v=)([\w-]{11})")
SENDING = re.compile(r"uploading|wird hochgeladen|% hochgeladen", re.I)
ARRIVED = re.compile(r"complete|process|check|finished|saved|abgeschlossen|verarbeit|überprüf|prüfung|fertig|gespeichert", re.I)
# YouTube gave up. The words “processed” and “check” are in these messages too, so they are looked at before ARRIVED.
ABANDONED = re.compile(r"abandon|(could ?n.t|could not|cannot|can.t) be processed|verarbeitung[^.]*abgebrochen|nicht verarbeitet", re.I)
BROKEN = re.compile(r"(upload|processing)[^.]*fail|fail[^.]*upload|(hochladen|upload|verarbeitung)[^.]*(fehlgeschlagen|abgebrochen)", re.I)
WINDOW_SECONDS = 25  # how long Studio may take to show its upload window
UPLOAD_SECONDS = 45 * 60
EDITOR_SECONDS = 20  # how long the parts of the editor for posts may take to appear
WAIT = 90  # seconds for a word about the post
LOOK = 15  # seconds until the new post shows the answers of its poll
TAGS = 500
TEXT, ANSWERS, ANSWER = 10_000, 4, 65  # of a post, and of the answers of a poll
POSTS = ("community", "poll")  # everything on the Posts tab
NOT_IN_GERMANY = "According to YouTube's own help, posts are currently not available in Germany"
TRY_IT = "Whether that is still so is not certain: a rehearsal shows if your channel has the editor."
# The requests that publish, from memory: no source confirms the names. Studio also saves a draft with the first one,
# and only the request that ends the draft counts.
SAVE = re.compile(r"/video_manager/metadata_update")
NO_DRAFT = "REMOVE_DRAFT_STATE"
CREATE = re.compile(r"/backstage/create_post")
POST_ID = re.compile(r'"postId": "([\w-]+)"')
NEW = re.compile(r"second|just now|sekunde|gerade eben", re.I)

# What Studio says when it will not go on. Matched against the whole page. The last one says nothing about the video itself.
STOPS: tuple[tuple[re.Pattern, type[DriverError], str], ...] = tuple(
    (re.compile(pattern, re.I), kind, message) for pattern, kind, message in (
        (r"verify it.s you|confirm it.s really you|bestätige deine identität", NeedsHuman, "Google wants to check that it is you"),
        (
            r"verify your phone number|verify to upload|longer than 15 minutes|bestätige deine telefonnummer", Rejected,
            "YouTube wants a confirmed phone number for this video, see youtube.com/verify",
        ),
        (r"daily upload limit|upload limit reached|tägliches uploadlimit", Rejected, "this channel has reached YouTube's upload limit for today"),
        (
            r"duplicate upload|video is a duplicate|processing abandoned|verarbeitung abgebrochen", Rejected,
            "YouTube refused the video as a duplicate or could not process it",
        ),
        (r"this video violates|cannot be published|blocked in all territories", Rejected, "YouTube blocked the video, see the page for the reason"),
        (r"oops, something went wrong|encountered unexpected problems", DriverError, "YouTube Studio had a problem"),
    )
)

DRAFT = "a private draft in YouTube Studio"  # the upload is real, also in a rehearsal
TITLE = Option("title", "Title", max_length=100, help="Without a title the first line of the text is used.")
VIDEO_OPTIONS = (
    TITLE,
    Option(
        "visibility", "Visibility", kind="select", default="public",
        choices=(("public", "Public"), ("unlisted", "Unlisted: only with the link"), ("private", "Private")),
    ),
    Option("tags", "Tags", kind="tags", help=f"Separated by commas, {TAGS} characters in total."),
    Option("playlist", "Playlist", help="The exact name of a playlist you already have."),
    Option("kids", "Made for kids", kind="switch", default=False, help="Only for videos aimed at children: comments are then switched off."),
    Option("ai", "Realistic content made or changed with AI", kind="switch", default=False, help="YouTube requires this note for realistic AI content."),
)


def _plain(text: str) -> str:
    return re.sub(r"[<>]", "", text).strip()  # YouTube refuses these two characters


def final_text(post_type: str, text: str, link: str) -> str:
    whole = f"{text}\n{link}".strip() if left_out(text, link) else text
    return close_lists(whole) if post_type in POSTS else _plain(whole)


def measure(post_type: str, text: str, link: str, _options: dict) -> int:
    return length(final_text(post_type, text, link))


def clean_tags(value) -> str:
    """The web interface sends a text with commas, scripts often send a list."""
    text = ",".join(map(str, value)) if isinstance(value, list | tuple) else str(value or "")
    return ", ".join(tag for tag in (word.strip().lstrip("#").strip() for word in re.split(r"[,\n]", _plain(text))) if tag)


def problems(post_type: str, _text: str, _link: str, options: dict) -> list[str]:
    found = []
    if options.get("channel") and not channel_id(options["channel"]):
        found.append("the channel ID in the settings of this account is not right, it starts with UC")
    if post_type not in POSTS:
        # YouTube counts the commas, and two quotes around a tag with spaces.
        tags = clean_tags(options.get("tags")).split(", ")
        over = length(",".join(f'"{tag}"' if " " in tag else tag for tag in tags)) - TAGS
        if over > 0:
            found.append(f"the tags are {over} characters too long (limit {TAGS} in total)")
    return found


def channel_id(value) -> str:
    """One Google account can own several channels, and only its ID says for certain which one is meant."""
    found = re.search(r"\bUC[\w-]{8,}", str(value))
    return found[0] if found else ""


PLATFORM = Platform(
    key="youtube",
    name="YouTube",
    color="#ff0033",
    method="browser",
    login_url="https://studio.youtube.com/",
    login_cookies=(("youtube.com", "LOGIN_INFO"),),
    risk="medium",
    risk_note=(
        "YouTube's official route for programs is its free API, which needs your own Google developer project."
        " Castwerk works without a key by using YouTube Studio in your browser. Google may ask you now and then to confirm that it is you."
    ),
    daily_limit=6,
    min_gap_minutes=10,
    text_length=length,
    measure=measure,
    problems=problems,
    types=(
        PostType(
            key="video",
            label="Video (wide)",
            # 256 GB and 12 hours are YouTube's limits. The shape has to stay wide: YouTube turns upright and square clips into Shorts.
            rule=MediaRule(
                kinds=("video",), min_count=1, min_aspect=1.25, target_aspect=16 / 9, max_width=3840, video_mb=256 * 1024, min_seconds=1, max_seconds=12 * 3600,
            ),
            max_text=5000,
            needs_title=True,
            options=VIDEO_OPTIONS,
            note="The text becomes the description. Videos over 15 minutes need a channel with a confirmed phone number.",
            alt_text="",
            leaves=DRAFT,
        ),
        PostType(
            key="short",
            label="Short",
            rule=MediaRule(
                kinds=("video",), min_count=1, max_aspect=1, target_aspect=9 / 16, max_width=2160, video_mb=256 * 1024, min_seconds=1, max_seconds=180, still_seconds=8,
            ),
            max_text=5000,
            needs_title=True,
            options=VIDEO_OPTIONS,
            note="Upright or square, up to 3 minutes. A picture becomes a clip of 8 seconds.",
            alt_text="",
            leaves=DRAFT,
        ),
        PostType(
            key="community",
            label="Community post",
            # Shape and size as in YouTube's help. Ten pictures is the figure of its API, the website may take fewer.
            rule=MediaRule(kinds=("image",), max_count=10, image_mb=16, min_aspect=0.4, max_aspect=2.5, image_format="keep"),
            max_text=TEXT,
            note=f"Text with or without pictures on the Posts tab of your channel. Always public. {NOT_IN_GERMANY}. {TRY_IT}",
            alt_text="",
        ),
        PostType(
            key="poll",
            label="Poll",
            rule=MediaRule(max_count=0),
            max_text=TEXT,
            needs_text=True,
            note=f"The text is the question, the link goes below it. On the Posts tab of your channel, always public. {NOT_IN_GERMANY}. {TRY_IT}",
            alt_text="",
            options=(answers_of(ANSWERS, ANSWER),),
        ),
    ),
    account_options=(
        Option(
            "channel", "Channel ID",
            help="Only needed if this Google account has several channels. It starts with UC; find it in YouTube under Settings → Advanced settings.",
        ),
    ),
)


async def publish(job: Job) -> Result:
    text = final_text(job.post_type, job.text, job.link)
    if length(text) > PLATFORM.type(job.post_type).max_text:
        raise Rejected("with everything that is added to it, the text is too long for YouTube")
    if found := problems(job.post_type, job.text, job.link, job.options):
        raise Rejected(found[0])
    return await (_community if job.post_type in POSTS else _video)(job, text)


# ---------------------------------------------------------------- videos and Shorts


def title_of(job: Job) -> str:
    title = _plain(job.title) or next((line for line in map(_plain, job.text.splitlines()) if line), "")
    short = title.encode("utf-16-le")[:200].decode("utf-16-le", "ignore")
    return title if short == title else short.rsplit(" ", 1)[0]


async def _video(job: Job, description: str) -> Result:
    title, tags = title_of(job), clean_tags(job.option("tags"))
    if not title:
        raise Rejected("a YouTube video needs a title")
    own = f"{title}\n{description}\n{tags}\n{job.option('playlist')}"
    async with tab(job, UPLOAD) as web:
        await web.click_if("skip_to_studio", 1)
        try:
            await web.upload("file", [job.files[0].path], WINDOW_SECONDS)
        except PageChanged:  # Studio sometimes opens without the upload window
            await web.click("create")
            await web.click("create_upload")
            await web.upload("file", [job.files[0].path])
        await _first_page(web, own)
        await _right_channel(web, job)
        warnings = await _describe(web, job, title, description, tags)
        await _to_last_page(web)
        await _choose_visibility(web, str(job.option("visibility", "public")))
        await _wait_for_upload(web, own)
        job.log("The upload is complete")
        link = await _video_link(web)
        await _close_popups(web)
        button = await web.enabled("publish", 120)
        await button.click(trial=True)  # find out now whether something covers the button, not after commit()
        answers = listen(web.page, SAVE, NO_DRAFT)
        job.commit(warnings)
        await button.click()
        await _published(web, own, answers)
        found = VIDEO_ID.search(await _video_link(web) or link)
        if not found:
            return Result("", warnings)
        return Result(f"https://www.youtube.com/{'shorts/' if job.post_type == 'short' else 'watch?v='}{found[1]}", warnings)


async def _problem(web: Web, own: str) -> DriverError | None:
    """What Studio refuses. The same words in the text of the user or in the list of older videos do not count."""
    text = await web.page.locator("body").inner_text()
    known = "\n".join([own, *await web.locate("older_videos").all_inner_texts()])
    return next((kind(message) for pattern, kind, message in STOPS if pattern.search(text) and not pattern.search(known)), None)


async def _check(web: Web, own: str) -> None:
    if problem := await _problem(web, own):
        raise problem


async def _first_page(web: Web, own: str) -> None:
    for _ in range(40):
        if await web.seen("title", 3):
            return
        await _check(web, own)
    await web.find("title", 1)


async def _right_channel(web: Web, job: Job) -> None:
    wanted = channel_id(job.option("channel"))
    shown = CHANNEL.search(web.page.url)
    if wanted and (not shown or shown[1] != wanted):
        raise NeedsHuman(
            "another YouTube channel is selected in this browser" if shown else "could not see which YouTube channel is selected",
            hint="Open the account, choose the right channel under “Switch account”, then try again.",
        )


async def _close_popups(web: Web) -> None:
    for _ in range(3):
        if not await web.click_if("popup", 0.3):
            return
        await web.page.wait_for_timeout(300)


async def _write(web: Web, name: str, text: str) -> None:
    """Insert everything in one go: typed letter by letter, every # opens a list that covers the buttons."""
    field = await web.find(name)
    for _ in range(3):
        await field.click()
        await web.page.keyboard.press("ControlOrMeta+a")
        await web.page.keyboard.press("Delete")
        if text:
            await web.page.keyboard.insert_text(text)
        await web.page.wait_for_timeout(400)
        arrived = await field.inner_text()
        await field.evaluate("e => e.blur()")
        if await web.seen("autocomplete"):
            await web.page.keyboard.press("Escape")  # only with an open list, otherwise it closes the upload window
        if "".join(arrived.split()) == "".join(text.split()):
            return
    raise PageChanged(f"the {name} did not arrive in YouTube Studio")


async def _tick(web: Web, name: str, seconds: float = 20) -> None:
    """Choose one of several, and make sure: the visibility and the notes about children and AI must never be wrong."""
    button = await web.find(name, seconds)
    await button.click()
    for _ in range(10):
        if await button.get_attribute("aria-checked") == "true":
            return
        await web.page.wait_for_timeout(200)
    raise PageChanged(f"could not choose “{name.replace('_', ' ')}” in YouTube Studio", hint="Nothing was published.")


async def _describe(web: Web, job: Job, title: str, description: str, tags: str) -> list[str]:
    warnings = []
    await _close_popups(web)
    await _write(web, "title", title)
    await _write(web, "description", description)
    await _tick(web, "kids_yes" if job.option("kids", False) else "kids_no")
    playlist = str(job.option("playlist")).strip()
    if playlist and not await _add_to_playlist(web, playlist):
        warnings.append(f"The playlist “{playlist}” was not found.")
    if tags and not await _add_tags(web, tags):
        warnings.append("The tags could not be added.")
    if job.option("ai", False):
        # The note is a rule of YouTube, so a video without it must not go out.
        await _show_more(web, "ai_yes")
        await _tick(web, "ai_yes", 5)
    return warnings


async def _show_more(web: Web, name: str) -> None:
    if not await web.seen(name):
        await web.click_if("show_more", 3)
        await web.seen(name, 3)


async def _add_tags(web: Web, tags: str) -> bool:
    try:
        await _show_more(web, "tags")
        field = await web.find("tags", 3)
        await field.fill(tags)
        await field.press("Enter")
        return True
    except (PageChanged, PlaywrightError):
        return False


async def _add_to_playlist(web: Web, title: str) -> bool:
    if not await web.click_if("playlists", 5):
        return False
    found = await web.click_if("playlist", 5, title=title)
    await web.click_if("playlist_done", 3)  # an open list would cover everything that follows
    return found


async def _to_last_page(web: Web) -> None:
    for _ in range(6):
        await _close_popups(web)
        if await web.seen("public", 0.5) or await web.seen("save_or_publish"):
            return
        await web.click("next")
        await web.page.wait_for_timeout(700)
    await web.find("public", 5)


async def _choose_visibility(web: Web, wanted: str) -> None:
    if not await web.seen(wanted, 2):
        await web.click_if("save_or_publish", 1)
    await _tick(web, wanted)


async def _wait_for_upload(web: Web, own: str) -> None:
    """The button works earlier, but the browser is closed afterwards and that would cut the upload off."""
    start = time.monotonic()
    label = web.locate("progress").filter(visible=True).first
    while time.monotonic() - start < max(UPLOAD_SECONDS, web.job.patience):
        text = await label.inner_text() if await label.count() else ""
        said = " ".join(text.split())[:200]
        if ABANDONED.search(said):
            raise Rejected(f"YouTube could not process the video: {said}")
        if BROKEN.search(said):
            raise DriverError(f"the upload to YouTube failed: {said}")
        if ARRIVED.search(text) and not SENDING.search(text):
            return
        if not text and time.monotonic() - start > 60:
            raise PageChanged("could not see how far the upload is", hint="Nothing was published. The unfinished video may be in Studio as a draft.")
        await _check(web, own)
        await web.page.wait_for_timeout(1500)
    raise DriverError("the upload to YouTube did not finish in time")


async def _video_link(web: Web) -> str:
    link = web.locate("video_link").first
    return (await link.get_attribute("href") or "") if await link.count() else ""


async def _published(web: Web, own: str, answers: list[dict]) -> None:
    """That the window closes proves nothing: Studio opens a new one, or answers that the video is no draft any more."""
    said = ""
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        await web.page.wait_for_timeout(1000)
        if await web.click_if("publish_anyway", 0):  # YouTube's own checks are still running
            continue
        if any((answer.get("overallResult") or {}).get("resultCode") == "UPDATE_SUCCESS" for answer in answers):
            return
        if await web.seen("published"):
            await web.page.wait_for_timeout(2000)  # Studio may still talk to the server, and its question may come late
            if not await web.click_if("publish_anyway", 0):
                return
        problem = await _problem(web, own)
        if isinstance(problem, Rejected | NeedsHuman):
            raise problem
        said = said or str(problem or "")
    raise RuntimeError("YouTube did not confirm the video" + (f": {said}" if said else ""))


# ---------------------------------------------------------------- community posts and polls


def _poll(job: Job) -> list[str]:
    given = answers(job.options)
    different = len({answer.casefold() for answer in given}) == len(given)
    if not job.text.strip() or not 2 <= len(given) <= ANSWERS or not different or max(map(length, given)) > ANSWER:
        raise Rejected(f"a poll on YouTube takes a question and 2 to {ANSWERS} different answers of {ANSWER} characters")
    return given


async def _community(job: Job, text: str) -> Result:
    warnings = []
    given = _poll(job) if job.post_type == "poll" else []
    channel = channel_id(job.option("channel"))
    async with tab(job, f"https://www.youtube.com/{f'channel/{channel}/posts' if channel else 'my_community'}?hl=en") as web:
        await _open_editor(web)
        await web.fill("editor", text)
        if given:
            await _add_poll(web, given)
        elif job.files:
            warnings += await _attach(web, job)
        if "http" in text and await web.seen("links_need_check"):
            warnings.append("YouTube shows links as plain text until you confirm them once for this channel, see “Verify” below the text field.")
        button = await web.enabled("post", job.patience)
        await button.click(trial=True)
        await web.seen("post_link", 8)
        before, _ = await _newest_post(web)
        old = letters(" ".join(await messages(web, "post_error")))
        replies = listen(web.page, CREATE)
        job.commit(warnings)
        await button.click()
        post = await _new_post(web, replies, before, old)
        if given and not await _shows(web, post, job.text, given):
            warnings.append("The post is online, but its answers were not seen on the page. Please check that the poll is complete.")
        return Result(f"https://www.youtube.com/post/{post}", warnings)


async def _open_editor(web: Web) -> None:
    await web.click_if("consent", 1)
    if await web.seen("editor", 2):
        return
    try:
        await web.click("open_editor", EDITOR_SECONDS)
    except PageChanged as error:  # signed out or a captcha would be another error
        raise PageChanged(
            f"YouTube shows no editor for posts here. {NOT_IN_GERMANY}",
            hint="It also offers none to supervised accounts and channels made for kids. Open the account and look at the Posts tab."
            " If the editor is there, the right channel may not be selected, or the page has changed.",
        ) from error
    await web.find("editor", EDITOR_SECONDS)


async def _add_poll(web: Web, given: list[str]) -> None:
    question = letters(await (await web.find("editor")).inner_text())
    await web.click("add_poll", EDITOR_SECONDS)
    fields = await _answer_fields(web, len(given))
    for number, answer in enumerate(given):
        await _type(fields.nth(number), answer)
    if [await field.input_value() for field in await fields.all()] != given:
        raise PageChanged("the answers of the poll did not arrive on the page", hint="Nothing was published.")
    if letters(await (await web.find("editor")).inner_text()) != question:
        raise PageChanged("the question changed while the answers were typed", hint="Nothing was published.")


async def _answer_fields(web: Web, wanted: int) -> Locator:
    """The poll starts with two answers. Every other one needs a click."""
    await web.find("poll_answer", EDITOR_SECONDS)
    await web.page.wait_for_timeout(500)
    fields = web.locate("poll_answer").filter(visible=True)
    while (there := await fields.count()) < wanted:
        await web.click("add_answer", EDITOR_SECONDS)
        try:
            await fields.nth(there).wait_for(timeout=5000)
        except PlaywrightTimeout as error:
            raise PageChanged(f"YouTube offers only {there} answers for this poll", hint="Nothing was published.") from error
    return fields


async def _type(field: Locator, answer: str) -> None:
    """With real keys: a project that posts polls reports that YouTube shows an inserted text, but publishes the poll without it."""
    await field.click()
    await field.press_sequentially(answer, delay=20)
    # What a US keyboard does not have, such as ü or an emoji, is inserted. So the last thing is always a real key.
    await field.press("Space")
    if await field.input_value() != answer:
        await field.press("Backspace")
        return
    # The field is full and takes no space. So the last letter that every keyboard has is typed once more.
    place = next((place for place in reversed(range(len(answer))) if " " < answer[place] <= "~"), None)
    if place is None:
        raise PageChanged(f"the answer “{answer}” fills the whole field and cannot be typed", hint="Nothing was published. Shorten it by one character.")
    for _ in answer[place + 1 :]:
        await field.press("ArrowLeft")
    await field.press("Backspace")
    await field.press_sequentially(answer[place])


async def _new_post(web: Web, answers: list[dict], before: str, old: str) -> str:
    """The ID of the new post. An empty editor proves nothing, and neither does an older post that only loads now."""
    said = ""
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        await web.page.wait_for_timeout(700)
        newest, age = await _newest_post(web)
        if newest and newest != before and (before or NEW.search(age)):
            return newest
        if found := POST_ID.search(json.dumps(answers)):
            return found[1]
        said = said or " ".join(await messages(web, "post_error", old))
        if REFUSED.search(said):
            raise Rejected(f"YouTube answered: {said}")
    raise RuntimeError("YouTube did not confirm the post" + (f". It says: {said}" if said else ""))


async def _newest_post(web: Web) -> tuple[str, str]:
    """The ID of the post on top, and what its links say: one of them is its age."""
    links = await web.locate("post_link").evaluate_all("list => list.map(a => [a.href, a.innerText])")
    posts: dict[str, str] = {}
    for link, text in links:
        if found := re.search(r"/post/([\w-]+)", link):
            posts[found[1]] = f"{posts.get(found[1], '')} {text}"
    return next(iter(posts.items()), ("", ""))


# The text of one post: everything around its link that holds no link to another post.
AROUND = """(links, id) => {
    const own = link => link.href.split('/post/')[1].split(/[?&#/]/)[0] === id, others = links.filter(link => !own(link));
    let box = links.find(own);
    while (box?.parentElement && !others.some(link => box.parentElement.contains(link))) box = box.parentElement;
    return box ? box.innerText : '';
}"""


async def _shows(web: Web, post: str, question: str, given: list[str]) -> bool:
    """A poll without its answers is the known failure, and the editor does not show it. The question may hold the same words."""

    def count(answer: str, text: str) -> int:
        return len(re.findall(rf"(?<!\w){re.escape(answer)}(?!\w)", " ".join(text.split())))

    end = time.monotonic() + LOOK
    with suppress(PlaywrightError):  # the post is online, whatever happens to the page now
        while time.monotonic() < end:
            text = await web.locate("post_link").evaluate_all(AROUND, post)
            if all(count(answer, text) > count(answer, question) for answer in given):
                return True
            await web.page.wait_for_timeout(700)
    return False


async def _attach(web: Web, job: Job) -> list[str]:
    """The image panel builds its file field anew every time, so only its own button works."""
    await web.click("add_image")
    async with web.page.expect_file_chooser() as waiting:
        await web.click("choose_image")
    chooser = await waiting.value
    paths = [file.path for file in job.files]
    many = chooser.is_multiple()
    await chooser.set_files(paths if many else paths[:1])
    await web.find("attached_image", 60)
    return [] if many or len(paths) == 1 else ["YouTube took only the first picture."]


DRIVER = Driver(PLATFORM, publish)
