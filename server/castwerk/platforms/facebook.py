"""Facebook through the normal website: the user's own profile or a Page.

Facebook has no interface for personal profiles, so everything goes through the website. Every video that is posted
there becomes a reel by itself.

Stories have a page of their own, facebook.com/stories/create. Its file field takes a photo or video without a click on
anything. What proves a story is the answer to the request that creates it and nothing else: a photo is only uploaded
after “Share to story”, and the page may move on to facebook.com/stories before anything has been sent.
"""

from __future__ import annotations

import asyncio
import re
from contextlib import suppress
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Request
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ..media import MediaRule
from ..web import BAD_FILE, Web, tab
from ._meta import Answers, close_popups, confirmed, refuse, signed_in, typed
from ._page import length, letters
from .base import Driver, DriverError, Job, NeedsHuman, NeedsLogin, Option, PageChanged, Platform, PostType, Rejected, Result

HOME = "https://www.facebook.com/"
CREATE = f"{HOME}stories/create"
LIMIT = 63_206
WAIT = 300  # seconds for the answer to a sent post, a video gets more
ALT = 1000  # how much of a description is typed. Facebook's own limit is not known.
STILL, REST = 2.0, 60  # seconds that the preview of a story has to stand still, and how long to wait for that
SHOWN, ARRIVAL = 30, 120  # seconds until a page is there, and until a file is seen on it
ADDRESS = re.compile(r"^(?:https?://)?(?:[\w-]+\.)?facebook\.com/(?P<path>[^#]+)$|^@?(?P<name>[\w.-]+)$", re.I)
AUDIENCE = "On your own profile the post gets the audience you chose last on Facebook, so set it once by hand."
SWITCH = "Open the account, click your profile picture and switch to the Page, then try again."
STORY_AUDIENCE = "The people who can see it are the ones you chose last for stories on Facebook (the gear next to “Your story”). Castwerk does not change that."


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
        PostType(
            key="story",
            label="Story",
            # 3 and 60 seconds stand in Facebook's own page: it cuts a longer video off without a word. A file size is
            # named nowhere, 250 MB is what another project sends at most.
            rule=MediaRule(
                min_count=1, max_count=1, min_aspect=9 / 16, max_aspect=9 / 16, target_aspect=9 / 16,
                max_width=1080, video_mb=250, min_seconds=3, max_seconds=60, slack=0,
            ),
            options=(Option("ai_label", "Label as made with AI", kind="switch", default=False),),
            max_alt=ALT,
            note=(
                "One photo or one video of 3 to 60 seconds, online for 24 hours. The website has no field for a text or a link here."
                f" Nobody is known to have tested videos above 30 seconds here. {STORY_AUDIENCE}"
            ),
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
    if job.post_type == "story":
        return await _story(job)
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


async def _acting_page(web: Web) -> str:
    """The number of the Page the browser is switched to. The cookie i_user exists only while it is one."""
    return next((cookie["value"] for cookie in await web.page.context.cookies(HOME) if cookie["name"] == "i_user"), "")


async def _act_as(web: Web, page: str) -> None:
    """Facebook posts as whoever the browser is switched to."""
    if not page:
        if await _acting_page(web):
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
    if not await _acting_page(web):
        raise NeedsHuman("could not switch to your Page", hint=SWITCH)


async def _attach(web: Web, job: Job) -> None:
    await web.upload("file", [file.path for file in job.files])
    await _arrived(web, "media", "upload_error")
    if not await web.gone("uploading", web.job.patience):
        raise PageChanged("the upload to Facebook did not finish")


async def _arrived(web: Web, sign: str, error: str) -> None:
    """Wait for the sign that Facebook shows the file, or for its message about it."""
    if await web.first_of([sign, error], ARRIVAL) == sign:
        return
    problem = web.locate(error).filter(visible=True).first
    if await problem.count() and (message := (await problem.inner_text()).strip()):
        raise (Rejected if BAD_FILE.search(message) else DriverError)(f"Facebook did not take the file: {message[:300]}")
    raise PageChanged("the file did not appear in the post")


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
    _refuse(status, body)


def _refuse(status: int, body: dict) -> None:
    if body.get("error") == 1357001:
        raise NeedsLogin("this account is signed out")
    refuse("Facebook", _told(body), status)


def _told(body: dict) -> str:
    errors = body.get("errors")
    first = errors[0] if isinstance(errors, list) and errors else {}
    told = [body.get("errorSummary"), body.get("errorDescription"), first.get("summary"), first.get("description")]
    return ": ".join(str(words) for words in told if words) or str(first.get("message") or "")


# ---------------------------------------------------------------- stories


async def _story(job: Job) -> Result:
    if len(job.files) != 1:
        raise Rejected("a story takes exactly one photo or video")
    file, page, ai = job.files[0], page_address(str(job.option("page"))), bool(job.option("ai_label", False))
    warnings = ["Facebook's website has no links in stories, so the link was left out."] if job.link else []
    async with tab(job, page or HOME) as web:
        await signed_in(web, "composer", "switch")
        await close_popups(web)
        await _act_as(web, page)
        if page and not await web.seen("composer", SHOWN):  # the browser may act as another Page, and only its own one offers this field
            raise PageChanged("could not make sure that this browser acts as your Page", hint=SWITCH)
        acting, name = await _acting_page(web), await _page_name(web) if page else ""
        await _open_creator(web, file.kind)
        before = await _pictures(web)
        await web.upload("story_file", [file.path])
        await _arrived(web, "share_story", "story_failed")
        await web.enabled("share_story", job.patience, "story_failed")
        if file.kind == "image" and (alt := " ".join(file.alt.split())):
            if not await _describe(web, alt[:ALT]):
                warnings.append("The description of the photo could not be added.")
            elif len(alt) > ALT:
                warnings.append(f"The description of the photo was cut after {ALT} characters.")
        await _label(web, ai)
        await _stand_still(web, before)
        button = await web.enabled("share_story", 60, "story_failed")
        await web.click_if("story_notice", 0)  # it may come late
        await button.click(trial=True)  # a window in front of it has to show up now and not after commit()
        answers = await _StoryAnswers(web, _creates_story).start()
        labels = await _labels(web)
        if ai and labels != [True]:
            raise PageChanged(
                "the AI label could not be switched on",
                hint="Castwerk finds this switch on English and German pages. Set the language of Facebook to one of them, or fill in the story by hand.",
            )
        if not ai and any(labels):
            warnings.append("The AI label could not be switched off.")
        await _check_author(web, acting, name)
        job.commit(warnings)
        await button.click()
        try:
            story = await confirmed(web, answers, _judge_story, "Facebook", WAIT)
        except RuntimeError as error:
            if " answered: " in str(error) and not answers.started and await _editor_is_back(web):  # a photo goes up before anything else
                raise Rejected(f"{error}. No story was sent") from error
            raise
        if file.kind == "video":
            job.log("Facebook may need some minutes until the video can be watched")
        return Result(story["url"], warnings)


def _same_name(one: str, other: str) -> bool:
    """“My Page Berlin” is not “My Page”, and “C++” is not “C#”. An emoji may be a picture in one of the two places."""
    return "".join(one.split()) == "".join(other.split()) or letters(one) == letters(other) and len(letters(other)) > 3


async def _page_name(web: Web) -> str:
    names = [name.strip().split("\n")[0] for name in await web.locate("page_name").filter(visible=True).all_inner_texts() if name.strip()]
    if not names:
        raise PageChanged("could not read the name of your Page, so nobody would know who the story belongs to", hint=SWITCH)
    return names[0]


async def _check_author(web: Web, acting: str, name: str) -> None:
    """The page for stories may act as somebody else than the one before. A mistake here would show the story of a Page to private friends."""
    wrong = await _acting_page(web) != acting
    if name:
        lines = [line for text in await web.locate("story_form").all_inner_texts() for line in text.split("\n") if line.strip()]
        shown = lines + [part for line in lines for part in re.split(r"[·•|]", line)]  # these may also belong to the name, such as “Col·legi”
        if not shown:
            raise PageChanged("could not see who this story would belong to", hint=f"Nothing was posted. {SWITCH}")
        wrong = wrong or not any(_same_name(part, name) for part in shown)
    if wrong:
        raise NeedsHuman(f"Facebook would not post this story as {f'“{name}”' if name else 'your own profile'}", hint=f"Nothing was posted. {SWITCH}")


async def _editor_is_back(web: Web) -> bool:
    share = web.locate("share_story").filter(visible=True).first
    return "/stories/create" in web.page.url and await share.count() > 0 and await share.get_attribute("aria-busy") != "true"


async def _open_creator(web: Web, kind: str) -> None:
    """The tile “Create a photo or video story” only opens the file field, which is there without it."""
    field = web.locate("story_file").first
    for _ in range(2):  # Facebook has led somebody away from this page, and the second visit worked
        await web.goto(CREATE)
        with suppress(PlaywrightTimeout):
            if "/stories/create" in web.page.url:
                await field.wait_for(state="attached", timeout=20_000)
        await web.click_if("story_notice", 1)
        if "/stories/create" in web.page.url and await field.count():
            break
    else:
        await signed_in(web, "composer", seconds=1)  # a question for the password or a check has its own error
        error = PageChanged("Facebook did not open its page for new stories", hint="Open facebook.com/stories/create in the window of this account to see what it shows.")
        await web.explain(error)
        raise error
    accepted = await field.get_attribute("accept") or ""
    if kind == "video" and accepted and "video" not in accepted:
        raise PageChanged("Facebook's website takes only photos as a story from this account", hint="Post the video as a reel, or share it in the app.")


async def _describe(web: Web, alt: str) -> bool:
    if await _write_description(web, alt):
        return True
    if await web.seen("story_alt_panel"):  # it may cover the button that sends, and the tool closes it as well
        await web.click_if("story_alt_tool", 1)
    return False


async def _write_description(web: Web, alt: str) -> bool:
    """Replace the description that Facebook writes by itself. The name of this tool is known in English only, the German one is a guess."""
    panel = web.locate("story_alt_panel")
    try:
        for _ in range(2):  # the tool ignores a click while Facebook still works on the photo
            if await web.seen("story_alt_panel", 6 if await web.click_if("story_alt_tool", 3) else 0):
                break
        outside = web.locate("share_story", panel).or_(web.locate("story_alt_tool", panel))
        if await panel.count() != 1 or await outside.count():  # its last button must be its own and not the one that sends
            return False
        custom, field = web.locate("story_alt_custom", panel).first, panel.locator("textarea").first
        await custom.evaluate("e => e.click()")
        await field.fill(alt, timeout=5000)
        if not await custom.is_checked() or await field.input_value() != alt:
            return False
        await panel.locator("[role=button]").last.click(timeout=5000)
        return await web.gone("story_alt_panel", 5)
    except PlaywrightError:
        return False


async def _labels(web: Web) -> list[bool]:
    return await web.locate("story_ai_label").evaluate_all("all => all.map(e => e.checked ?? e.getAttribute('aria-checked') === 'true')")


async def _label(web: Web, wanted: bool) -> None:
    """Press the switch for the AI label if it stands wrong. Whether that worked is read later."""
    switch = web.locate("story_ai_label")
    if wanted:
        with suppress(PlaywrightTimeout):
            await switch.first.wait_for(state="attached", timeout=5000)
    if await _labels(web) == [not wanted]:
        await switch.first.evaluate("e => e.click()")  # the visible part is drawn next to the real field


async def _pictures(web: Web) -> list[list]:
    """What stands where the preview is: the source of each picture, its place and that of its frame."""
    return await web.locate("story_preview").evaluate_all(
        """all => all.map(e => {
            const source = e.currentSrc || e.src || e.tagName, places = [e, e.parentElement].map(x => x.getBoundingClientRect());
            return [source.length + source.slice(-100), ...places.flatMap(r => [r.width, r.height, r.x, r.y]).map(Math.round)];
        })"""
    )


async def _stand_still(web: Web, before: list[list]) -> None:
    """Facebook draws a photo the way its preview stands at the click. Pressed too early, somebody's story came out 10 % too tall.
    ``before`` are the pictures on the page without the file, such as those of the tiles."""
    now = asyncio.get_running_loop().time
    known, seen, end, since = {source for source, *_ in before}, [], now() + REST, now()
    while now() < end:
        found = [row for row in await _pictures(web) if row[0] not in known and min(row[1:3]) > 50]
        if found != seen or not found:
            seen, since = found, now()
        elif now() - since >= STILL:
            return
        await web.page.wait_for_timeout(200)
    if not seen:
        raise PageChanged("the file did not appear in the preview of the story")
    raise DriverError("the preview of the story did not come to rest")


def _creates_story(request: Request) -> bool:
    return "/api/graphql" in request.url and b"StoriesCreateMutation" in (request.post_data_buffer or b"")


class _StoryAnswers(Answers):
    """No message on the page confirms a story: “Story posted” is only there for screen readers, and nobody has tested what it is worth."""

    async def _visible(self, name: str) -> list[str]:
        return [*await super()._visible(name), *await super()._visible("story_failed")] if name == "post_failed" else []


def _dig(found: Any, *path: str | int) -> Any:
    for step in path:
        try:
            found = found[step]
        except (KeyError, IndexError, TypeError):
            return None
    return found


def _judge_story(status: int, body: dict) -> dict | None:
    created = _dig(body, "data", "story_create")
    card = _dig(created, "items", 0, "story", "id") or _dig(created, "story_id") or _dig(created, "story", "id")
    if card and status < 400 and not body.get("errors"):
        return {"url": _story_address(created, str(card))}
    if card:
        raise RuntimeError(f"Facebook answered with a new story and an error: {_told(body)[:300] or status}")
    _refuse(status, body)


def _story_address(created: dict, card: str) -> str:
    """The address has the number of the collection and that of the story. It is only built when the answer itself says
    that this story is in this collection, which it does not when an older one is still online."""
    bucket = _dig(created, "viewer", "actor", "story_bucket", "nodes", 0)
    number = str(_dig(bucket, "id") or "")
    if _dig(bucket, "first_story_to_show", "id") != card or not number.isdecimal() or not re.fullmatch(r"[\w=-]+", card, re.A):
        return ""
    return f"{HOME}stories/{number}/{card}/"


DRIVER = Driver(PLATFORM, publish)
