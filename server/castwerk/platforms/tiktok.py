"""TikTok: videos and photo posts through TikTok Studio, stories through the phone app.

The official posting API only makes public posts for reviewed products, and TikTok turns away tools for people's
own accounts. Studio is the website TikTok offers creators for uploading, so that is what this driver uses.
Selectors come from tiktok-uploader, Vespera and the publisher notes of Khasky (all MIT licensed).
"""

from __future__ import annotations

import re
import time
import unicodedata
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator

from ..media import MediaRule
from ..selector_table import selectors
from ..web import Web, tab
from ._page import REFUSED, length, letters, listen, messages
from .base import Driver, DriverError, Job, NeedsHuman, Option, PageChanged, Platform, PostType, Rejected, Result, left_out

STUDIO = "https://www.tiktok.com/tiktokstudio"
MARKS = "".join(filter(lambda c: unicodedata.category(c)[0] == "M", map(chr, range(0x300, 0x11000))))  # part of a letter, e.g. in Hindi
TAG = re.compile(rf"((?<!\S)#\w[\w{MARKS}]*|\n)")
HOPELESS = re.compile(r"too (long|short|large|small)|format|not supported|at least|exceed|zu (lang|kurz|groß|klein)|nicht unterstützt", re.I)
CREATE = re.compile(r"/web/project/post/(v\d+/?)?(\?|$)")  # the request that creates the post
WAIT = 120  # seconds for a word about the post
UPLOAD_SECONDS = 45 * 60
SUGGESTION_SECONDS = 5  # how long the list of hashtags may take


# ---------------------------------------------------------------- catalogue


def final_text(text: str, link: str) -> str:
    return f"{text}\n{link}".strip() if left_out(text, link) else text


def measure(_post_type: str, text: str, link: str, _options: dict) -> int:
    return length(final_text(text, link))


VISIBILITY = Option(
    "visibility", "Who can see it", kind="select", default="everyone",
    choices=(("everyone", "Everyone"), ("friends", "Friends"), ("private", "Only me")),
)
COMMENTS = Option("comments", "Allow comments", kind="switch", default=True)
AI = Option("ai", "Label as AI-generated", kind="switch", default=False, help="TikTok requires the label for realistic AI pictures, videos and voices.")

PLATFORM = Platform(
    key="tiktok",
    name="TikTok",
    color="#fe2c55",
    method="browser",
    login_url="https://www.tiktok.com/login?lang=en",
    login_cookies=(("tiktok.com", "sessionid"),),
    risk="medium",
    risk_note=(
        "TikTok does not allow tools that work around its systems. Castwerk uses TikTok's own upload page in your browser at"
        " a human pace; what people report is mostly posts with little reach, rarely blocked accounts."
    ),
    daily_limit=5,
    min_gap_minutes=30,
    text_length=length,
    measure=measure,
    types=(
        PostType(
            key="video",
            label="Video",
            # 60 minutes is TikTok's figure for the website. It names no file size there, 4 GB is the limit of its API.
            rule=MediaRule(kinds=("video",), min_count=1, video_mb=4000, min_seconds=3, max_seconds=3600, still_seconds=7),
            max_text=2200,
            options=(
                VISIBILITY,
                COMMENTS,
                Option("reuse", "Allow duets, stitches and other reuse", kind="switch", default=True),
                AI,
            ),
            note="Upright or wide. A picture becomes a clip of 7 seconds.",
            alt_text="",
        ),
        PostType(
            key="photos",
            label="Photos",
            rule=MediaRule(kinds=("image",), min_count=1, max_count=35, image_mb=50, image_format="keep"),
            max_text=4000,
            options=(Option("title", "Headline", max_length=90, help="Shown in the feed above the text."), VISIBILITY, COMMENTS, AI),
            note="Up to 35 pictures to swipe through. Upright pictures fill the screen.",
            alt_text="",
        ),
        PostType(
            key="story",
            label="Story",
            # TikTok publishes no figure for the length of a story, 60 seconds is an assumption.
            rule=MediaRule(min_count=1, min_aspect=9 / 16, max_aspect=9 / 16, target_aspect=9 / 16, max_width=1080, min_seconds=1, max_seconds=60),
            method="phone",
            default_mode="assist",
            note="Stories exist only in the phone app. Castwerk opens the file there and you tap “Your Story”.",
            alt_text="",
        ),
    ),
)


async def publish(job: Job) -> Result:
    if job.post_type == "story":
        return await _story(job)
    photos = job.post_type == "photos"
    text = final_text(job.text, job.link)
    if length(text) > PLATFORM.type(job.post_type).max_text:
        raise Rejected("with everything that is added to it, the text is too long for TikTok")
    own = letters(f"{job.title} {text}")
    started = time.time()
    async with tab(job, f"{STUDIO}/upload?tab=photo&lang=en" if photos else f"{STUDIO}/upload?from=upload&lang=en") as web:
        await _hide_tour(web)
        await _close_popups(web, 2)
        await _choose_files(web, job, photos)
        await _close_popups(web, 2)
        warnings = await _fill_in(web, job, photos, text)
        button = await _ready(web, own)
        earlier = await _listed(web)
        answers = listen(web.page, CREATE)
        old = letters(" ".join(await messages(web, "sent") + await messages(web, "send_error")))
        job.commit(warnings)
        await button.click()
        clear = await _confirmed(web, answers, own + old)
        url = await _find_url(web, job, photos, started, earlier)
        if not url and not clear and not any(answer.get("status_code") == 0 for answer in answers):  # it may arrive last
            raise RuntimeError("TikTok opened the list of your posts, but does not show the new one there")
        return Result(url, warnings if url else [*warnings, "TikTok took the post, but does not show it in the list of your posts yet."])


# ---------------------------------------------------------------- the page itself


async def _hide_tour(web: Web) -> None:
    """The guided tour covers the whole form and comes back when it is removed, so it is only made invisible."""
    await web.page.evaluate(
        "css => { const sheet = new CSSStyleSheet(); sheet.replaceSync(css);"
        " document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet]; }",
        ", ".join(web.css("tour")) + " { display: none !important }",
    )


async def _close_popups(web: Web, seconds: float = 0.3) -> None:
    """Never look for a plain “Cancel” here: on this page it stops the upload."""
    for _ in range(4):
        name = await web.first_of(("cookies", "got_it", "not_now", "no_content_check"), seconds)
        if not name or not await web.click_if(name, 0):
            return
        await web.page.wait_for_timeout(400)
        seconds = 0.6


async def _stop_for_captcha(web: Web) -> None:
    if await web.seen("captcha"):
        raise NeedsHuman("TikTok wants to check that you are human")


async def _choose_files(web: Web, job: Job, photos: bool) -> None:
    paths = [file.path for file in job.files]
    if photos:
        await web.click_if("photos_tab", 5)
        if await web.seen("select_photos", 20):
            async with web.page.expect_file_chooser() as waiting:
                await web.click("select_photos")
            await (await waiting.value).set_files(paths)
        else:
            await web.upload("photo_file", paths)
    else:
        await web.find("any_file", 60, visible=False)
        await web.upload("video_file" if await web.locate("video_file").count() else "any_file", paths)
    if not await web.first_of(("caption", "upload_error", "captcha") if photos else ("caption", "any_editor", "upload_error", "captcha"), 120):
        await web.find("caption", 1)  # explains what the page shows instead
    await _stop_if_refused(web)
    await _stop_for_captcha(web)


async def _stop_if_refused(web: Web, own: str = "") -> None:
    if found := await messages(web, "upload_error", own):
        raise (Rejected if HOPELESS.search(found[0]) else DriverError)(f"TikTok did not take the file: {found[0]}")


async def _ready(web: Web, own: str) -> Locator:
    """TikTok keeps the button locked until the upload and its own processing are done."""
    await web.find("send", 60)
    covered = 0
    end = time.monotonic() + max(UPLOAD_SECONDS, web.job.patience)
    while time.monotonic() < end:
        await _stop_if_refused(web, own)
        await _stop_for_captcha(web)
        await _close_popups(web)
        try:
            button = await web.enabled("send", 5)
        except PageChanged:
            continue
        try:
            await button.click(trial=True, timeout=5000)  # find out now whether something covers the button, not after commit()
            return button
        except PlaywrightError as error:
            covered += 1
            if covered == 4:
                raise PageChanged("something covers the button on the TikTok page", hint="Open the account and close what it shows.") from error
    raise DriverError("the upload to TikTok did not finish in time")


# ---------------------------------------------------------------- the form

SHUT = "Nothing was posted. Open the account to see what TikTok offers there."


async def _fill_in(web: Web, job: Job, photos: bool, text: str) -> list[str]:
    warnings = []
    await _write_caption(web, job, text)
    if photos and job.title:
        if await web.seen("title", 5):
            await web.fill("title", job.title)
        else:
            warnings.append("TikTok showed no field for the headline.")
    await _set_audience(web, job, job.option("visibility", "everyone"))
    if not job.option("comments", True) and not await _untick(web, "comments_box"):
        raise PageChanged("comments could not be switched off", hint=SHUT)
    if not photos and not job.option("reuse", True) and not await _forbid_reuse(web):
        raise PageChanged("reuse of the video could not be switched off", hint=SHUT)
    if job.option("ai", False):
        await _label_ai(web)
    return warnings


def _bare(text: str) -> str:
    return re.sub(r"[\s\u200b\ufeff]+", "", text).casefold()


async def _write_caption(web: Web, job: Job, text: str) -> None:
    """Replace the file name that TikTok fills in. When picking hashtags spoils the text, write it again without."""
    editor = await web.find("caption" if await web.seen("caption") else "any_editor")
    leftward = any(unicodedata.bidirectional(letter) in ("R", "AL") for letter in text)  # the arrow keys go the other way then
    for link_tags in (True, False):
        await editor.focus()  # hints cover the editor, so a click could hit the wrong thing
        await web.page.keyboard.press("ControlOrMeta+a")
        await web.page.keyboard.press("Delete")
        plain = []
        after_tag = False
        for part in TAG.split(text):
            if part == "\n":
                if await web.seen("suggestions"):
                    await web.page.keyboard.press("Escape")  # Enter would pick an entry of the open list
                await web.page.keyboard.press("Enter")
            elif link_tags and TAG.fullmatch(part):
                after_tag = await _pick_tag(web, editor, part)
                if not after_tag:
                    plain.append(part)
                continue
            elif part:
                # “#live.”: take the space behind the tag out again. Directly after the tag, the text would become a part of it.
                if after_tag and part[0] != " " and not leftward:
                    await web.page.keyboard.insert_text(part[0])
                    for key in ("ArrowLeft", "Backspace", "ArrowRight"):
                        await web.page.keyboard.press(key)
                    part = part[1:]
                elif after_tag and part[0] == " ":
                    part = part[1:]
                if part:
                    await web.page.keyboard.insert_text(part)
            after_tag = False
        await web.page.wait_for_timeout(500)
        if _bare(await editor.inner_text()) == _bare(text):
            if plain or (not link_tags and TAG.search(text.replace("\n", " "))):
                job.log(f"TikTok did not link these hashtags: {' '.join(plain) or 'all'}", "warning")
            return
    raise PageChanged("the text did not arrive in the TikTok editor")


async def _pick_tag(web: Web, editor: Locator, tag: str) -> bool:
    """A hashtag only becomes a link when it is taken from the list that opens while typing it."""
    await web.page.keyboard.type(tag, delay=90)
    if await web.click_if("suggestion", SUGGESTION_SECONDS, tag=tag[1:]):
        await web.page.wait_for_timeout(300)
    else:
        # A tag nobody has used yet is offered as a new one, and Enter takes it. Without a list Enter is a new line.
        await web.page.keyboard.press("Enter")
        await web.page.wait_for_timeout(400)
        if (await editor.inner_text()).endswith("\n"):
            await web.page.keyboard.press("Backspace")
            return False
    if not (await editor.inner_text())[-1:].isspace():
        await web.page.keyboard.insert_text(" ")
    return True


async def _set_audience(web: Web, job: Job, wanted: str) -> None:
    label = re.compile(web.table[f"audience_{wanted}"], re.I)
    if await web.seen("audience", 3):
        field = web.locate("audience").filter(visible=True).first
        if label.search(await field.inner_text()):
            return
        await field.click()
        choice = web.locate("audience_choice").filter(has_text=label, visible=True).first
        try:
            await choice.click(timeout=8000)
            await web.page.wait_for_timeout(400)
            if label.search(await field.inner_text()):
                return
        except PlaywrightError:
            await web.page.keyboard.press("Escape")
    if wanted != "everyone":  # never show something to everyone by accident
        raise PageChanged("could not choose who may see the post", hint=SHUT)
    job.log("TikTok does not offer “Everyone” here, the setting of the account is used", "warning")


async def _show_more(web: Web, name: str) -> bool:
    if not await web.locate(name).count():
        await web.click_if("show_more", 2)
        await web.page.wait_for_timeout(600)
    return bool(await web.locate(name).count())


async def _untick(web: Web, name: str) -> bool:
    try:
        if not await _show_more(web, name):
            return False
        box = web.locate(name).first
        if await box.is_checked():
            await box.click(force=True)  # the real checkbox lies invisible under a drawn one
        return not await box.is_checked()
    except PlaywrightError:
        return False


async def _forbid_reuse(web: Web) -> bool:
    if await _untick(web, "reuse_box"):
        return True
    return await _untick(web, "duet_box") and await _untick(web, "stitch_box")  # older accounts


async def _label_ai(web: Web) -> None:
    """The label is a rule of TikTok, so a post without it must not go out."""
    if await _show_more(web, "ai_switch"):
        switch = web.locate("ai_switch").first
        on = "e => e.dataset.state === 'checked' || e.getAttribute('aria-checked') === 'true'"
        if await switch.evaluate(on):
            return
        await switch.click(force=True)
        await web.click_if("ai_confirm", 3)
        for _ in range(10):
            if await switch.evaluate(on):
                return
            await web.page.wait_for_timeout(300)
    raise PageChanged("could not switch on the label for AI-generated content", hint="Nothing was posted.")


# ---------------------------------------------------------------- after the button


def _on_the_list(web: Web) -> bool:
    return urlsplit(web.page.url).path.startswith("/tiktokstudio/content")


async def _confirmed(web: Web, answers: list[dict], known: str) -> bool:
    """TikTok answers the request, shows a message or moves on to the list of posts. False: only the last, so the post has to be in that list."""
    said, asked = "", False
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        while answers:
            answer = answers.pop(0)
            if answer.get("status_code") == 0:
                return True
            said = str(answer.get("status_msg") or said)[:300]
        if await messages(web, "sent", known):
            return True
        if _on_the_list(web):
            return False
        said = said or " ".join(await messages(web, "send_error", known))
        if REFUSED.search(said):
            raise Rejected(f"TikTok answered: {said}", hint="Often a limit for new accounts or too many posts. Try it by hand in the account.")
        await _stop_for_captcha(web)
        if not asked and await web.seen("send_anyway"):  # “Continue to post?” while checks are still running
            asked = True  # a second click could post twice
            await web.click("send_anyway")
        await web.page.wait_for_timeout(600)
    raise RuntimeError("TikTok did not confirm the post" + (f". It says: {said}" if said else ""))


async def _listed(web: Web) -> set[str]:
    """The ids of the posts that are in the list before the button is pressed, read in a second tab."""
    page = await web.page.context.new_page()
    try:
        await page.goto(f"{STUDIO}/content?lang=en", wait_until="domcontentloaded")
        links = Web(page, web.job).locate("my_posts")
        await links.first.wait_for(state="attached", timeout=6000)
        return set(re.findall(r"/(?:video|photo)/(\d{15,22})", " ".join(await links.evaluate_all("list => list.map(a => a.href)"))))
    except PlaywrightError:
        return set()  # a new account has no posts, and the time still tells most of the others apart
    finally:
        await page.close()
        await web.page.bring_to_front()


async def _find_url(web: Web, job: Job, photos: bool, started: float, earlier: set[str]) -> str:
    """Look for the post in the list of the account. The upper half of an id is the time it was made."""
    try:
        for attempt in range(4):
            if attempt or not _on_the_list(web):
                await web.page.goto(f"{STUDIO}/content?lang=en", wait_until="domcontentloaded")
            await web.seen("my_posts", 6)
            links = await web.locate("my_posts").evaluate_all("list => list.map(a => a.href)")
            found = [match for link in links if (match := re.search(r"(?:/@([^/?]+))?/(?:video|photo)/(\d{15,22})", link))]
            newest = max((match for match in found if match[2] not in earlier), key=lambda match: int(match[2]), default=None)
            if newest and int(newest[2]) >> 32 >= started - 120:
                handle = newest[1] or (job.account.get("handle") or "").lstrip("@")
                return f"https://www.tiktok.com/@{handle}/{'photo' if photos else 'video'}/{newest[2]}"
            await web.page.wait_for_timeout(3000)
    except PlaywrightError:
        pass  # the post is online, only its address is missing
    return ""


# ---------------------------------------------------------------- stories


async def _story(job: Job) -> Result:
    """For the user the file is handed over by “Share”. Alone, the way through the profile is taken, because it is proven."""
    recipe = dict(selectors(job.config, "tiktok")["story_app"])
    kind = job.files[0].kind
    recipe["steps"] = [step for step in recipe["steps"] if step.get("only", kind) == kind]  # TikTok adds music to pictures
    if job.mode != "assist":
        recipe["share"] = recipe.get("share_unattended", False)
    return await job.phone.publish_story(job, recipe)


DRIVER = Driver(PLATFORM, publish)
