"""Ko-fi through the normal website, because it has no programming interface for posts.

The terms of Ko-fi bar automatic use, so this account type starts in assist mode. The editor sits on the creator's own
page. Ko-fi cuts long texts without a word, so every length is checked before and every field after typing.

Some buttons of Ko-fi only listen to the click event itself and ignore a real mouse, hence _press().
"""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Request, Response
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ..media import MediaRule
from ..web import Web, tab
from ._page import length
from .base import Driver, Job, NeedsLogin, Option, PageChanged, Platform, PostType, Rejected, Result, left_out

HANDLE = re.compile(r"^(?:(?:https?://)?(?:www\.)?ko-fi\.com/)?@?([\w-]+)/?$", re.I)
# A bracket belongs to the address only as a pair: “(see https://example.com)”, but …/wiki/Stream_(Begriff)
ADDRESS = re.compile(r"""https?://(?:\([^\s<>"()]*\)|[^\s<>"()])*(?:\([^\s<>"()]*\)|[^\s<>"().,;:!?\]}'])""")
SITE = re.compile(r"https://(?:[\w-]+\.)*ko-fi\.com/(?!cdn-cgi/)", re.I)
WAIT = 90  # seconds for the answer to a sent post
FIREWALL = re.compile(r"getting a lot of traffic", re.I)  # the same words as in the selector
LIMITS = {"update": 800, "image": 700, "article": 40_000}
ALT = 500
AUDIENCES = (("everyone", "Everyone"), ("supporters", "Supporters"), ("members", "Members"))
SET_ARTICLE = """html => {
  const editor = window.FroalaEditor?.INSTANCES?.[0];
  if (!editor) return false;
  editor.html.set(html);
  editor.undo.saveStep();
  editor.events.trigger('contentChanged');
  return true;
}"""


def final_text(text: str, link: str) -> str:
    text = text.replace("\r\n", "\n").strip()
    return f"{text}\n\n{link}".strip() if left_out(text, link) else text


def problems(_type: str, _text: str, _link: str, options: dict) -> list[str]:
    name = str(options.get("handle") or "").strip()
    return [f"“{name}” in the settings of the account is not a Ko-fi name"] if name and not HANDLE.match(name) else []


PLATFORM = Platform(
    key="kofi",
    name="Ko-fi",
    color="#ff5e5b",
    method="browser",
    login_url="https://ko-fi.com/account/login",
    # Not confirmed: these are the standard names of the framework Ko-fi appears to use. Guests never get them.
    login_cookies=(("ko-fi.com", ".AspNet.ApplicationCookie"), ("ko-fi.com", ".AspNetCore.Identity.Application"), ("ko-fi.com", ".ASPXAUTH")),
    risk="medium",
    risk_note=(
        "The terms of Ko-fi bar automatic use of the site, and your income runs through this account. Assist mode fills in the"
        " post and lets you press the button. Switch to automatic only if you accept that risk."
    ),
    account_options=(Option("handle", "Ko-fi name", required=True, max_length=60, help="The part after ko-fi.com/ in the address of your page."),),
    default_mode="assist",
    daily_limit=5,
    min_gap_minutes=30,
    text_length=length,
    measure=lambda _type, text, link, _options: length(final_text(text, link)),
    problems=problems,
    types=(
        PostType(
            key="update",
            label="Short update",
            rule=MediaRule(kinds=("image",), max_count=1, max_width=4096, image_mb=25),
            max_text=LIMITS["update"],
            alt_text="",
            needs_text=True,
        ),
        PostType(
            key="image",
            label="Image post",
            # Ko-fi advertises up to 8 images, but how its dialog takes several is not documented yet.
            rule=MediaRule(kinds=("image",), min_count=1, max_count=1, max_width=4096, image_mb=25),
            max_text=LIMITS["image"],
            alt_text="",
            options=(
                Option("title", "Title", max_length=50),
                Option("audience", "Who can see it", kind="select", default="everyone", choices=AUDIENCES),
            ),
        ),
        PostType(
            key="article",
            label="Blog post",
            rule=MediaRule(kinds=("image",), max_count=1, image_mb=10),
            max_text=LIMITS["article"],
            max_alt=ALT,
            needs_text=True,
            options=(
                Option("title", "Title", required=True, max_length=70),
                Option("tags", "Tags", kind="tags"),
            ),
            note="An empty line starts a new paragraph. The image appears above the text.",
        ),
    ),
)


async def publish(job: Job) -> Result:
    text = final_text(job.text, job.link)
    if length(text) > LIMITS[job.post_type]:
        raise Rejected(f"the text is too long for Ko-fi (limit {LIMITS[job.post_type]}, the link counts too)")
    title = " ".join(job.title.split())
    if job.post_type == "article":
        return await _article(job, title, text)
    found = HANDLE.match(str(job.option("handle")).strip())
    if not found:
        raise Rejected("enter your Ko-fi name in the settings of this account, the part after ko-fi.com/")
    page = f"https://ko-fi.com/{found[1]}"
    async with tab(job, page) as web:
        await web.click_if("cookies")
        if job.post_type == "update":
            await _update(web, job, text)
        else:
            await _image(web, job, title, text)
    # Ko-fi gives these posts no address of their own, they only appear on this page.
    return Result(f"{page}/posts")


async def _update(web: Web, job: Job, text: str) -> None:
    await _own_page(web, "quick_open", "update_text")
    if not await web.seen("update_text"):
        await web.click("quick_open")
    if job.files:
        await _add_picture(web, job.files[0].path)
    await _fill(web, "update_text", text)
    await web.enabled("update_send", job.patience)

    async def emptied(answers: Answers) -> bool:
        left = await web.locate("update_text").filter(visible=True).evaluate_all("all => all.map(e => e.value)")
        return answers.good and not any(text.strip() for text in left)

    await _send(web, job, text, lambda: _press(web, "update_send"), emptied)


async def _add_picture(web: Web, path: Path) -> None:
    pictures = web.locate("update_pictures").filter(visible=True)
    before = await pictures.count()
    await web.upload("update_file", [path])
    for _ in range(40):
        if await pictures.count() > before:
            return
        await web.page.wait_for_timeout(500)
    if not await web.locate("update_file").first.evaluate("e => e.files.length"):
        raise PageChanged("the picture did not arrive in the post")


async def _image(web: Web, job: Job, title: str, text: str) -> None:
    if length(title) > 50:
        raise Rejected("the title is too long for a Ko-fi image post (limit 50)")
    await _own_page(web, "create_menu")
    await _press(web, "create_menu")
    if await web.first_of(["create_image", "create_more"], 15) == "create_more":
        await _press(web, "create_more")
    try:
        async with web.page.expect_file_chooser(timeout=20_000) as waiting:
            await _press(web, "create_image")
        chooser = await waiting.value
    except PlaywrightTimeout:
        raise PageChanged("Ko-fi did not ask for the picture") from None
    await chooser.set_files([file.path for file in job.files])
    await web.find("image_title", 60)
    await _fill(web, "image_title", title)
    await _fill(web, "image_text", text)
    if job.option("audience", "everyone") != "everyone":
        await _audience(web, dict(AUDIENCES)[job.option("audience")])
    button = await web.enabled("image_send", job.patience)

    async def closed(answers: Answers) -> bool:
        return answers.good and not await web.seen("image_title")

    await _send(web, job, f"{title} {text}", button.click, closed)


async def _article(job: Job, title: str, text: str) -> Result:
    if not title:
        raise Rejected("a Ko-fi blog post needs a title")
    if length(title) > 70:
        raise Rejected("the title is too long for a Ko-fi blog post (limit 70)")
    warnings: list[str] = []
    async with tab(job, "https://ko-fi.com/blog/editor?back=true") as web:
        await web.click_if("cookies")
        await web.find("article_title", 40)
        await _fill(web, "article_title", title)
        body = await web.find("article_body", 40)
        # Ko-fi strips formatting from pasted text and mixes up typed text, but its own editor function works.
        if not await web.page.evaluate(SET_ARTICLE, to_html(text)):
            raise PageChanged("the text editor of Ko-fi did not start")
        if "".join((await body.inner_text()).split()) != "".join(text.split()):
            raise PageChanged("the text did not arrive in the editor")
        if job.files:
            await web.upload("article_cover", [job.files[0].path])
            await web.find("article_preview", job.patience)
            if job.files[0].alt:
                await _describe(web, job.files[0].alt[:ALT], warnings)
        if tags := _tags(job.option("tags")):
            await _fill(web, "article_tags", tags)
        await _press(web, "publish_menu")
        button = await web.enabled("publish_now", 60)

        async def press() -> None:
            try:
                await button.click(timeout=10_000)
            except PlaywrightError:
                # The question "Publish now?" may already cover the button, which looks like a failed click.
                if not await web.seen("publish_confirm", 5):
                    raise
            if await web.seen("publish_confirm", 15):
                await web.click("publish_confirm")

        async def online(_answers: Answers) -> bool:
            return bool(re.search(r"ko-fi\.com/post/", web.page.url, re.I))

        await _send(web, job, f"{title} {text}", press, online, warnings)
        return Result(web.page.url.split("?")[0], warnings)


async def _own_page(web: Web, *names: str) -> None:
    """The page is public. Only its owner sees the buttons for new posts."""
    found = await web.first_of([*names, "login_link"], 30)
    if found == "login_link":
        raise NeedsLogin("this account is signed out")
    if not found:
        raise PageChanged(
            f"there is no button for a new post on {web.page.url}",
            hint="Check that the Ko-fi name in the account settings belongs to the account you are signed in with.",
        )


async def _audience(web: Web, wanted: str) -> None:
    """Never go on when this fails: a post for members must not become public."""
    choice = await web.find("image_audience", 10)
    labels = await choice.locator("option").all_inner_texts()
    label = next((label for label in labels if wanted.lower() in label.lower()), None)
    if label is None:
        raise PageChanged(f"Ko-fi does not offer “{wanted}” as audience")
    await choice.select_option(label=label.strip())
    if (await choice.evaluate("e => e.selectedOptions[0]?.label")).strip() != label.strip():
        raise PageChanged(f"“{wanted}” cannot be chosen as audience")


async def _describe(web: Web, alt: str, warnings: list[str]) -> None:
    try:
        await _press(web, "article_alt_open", 5)
        await web.fill("article_alt", alt, 5)
    except (PageChanged, PlaywrightError):
        warnings.append("The description of the image could not be saved.")


async def _press(web: Web, name: str, seconds: float = 20) -> None:
    await (await web.find(name, seconds)).evaluate("e => e.click()")


async def _fill(web: Web, name: str, text: str) -> None:
    await web.fill(name, text)
    if (await (await web.find(name)).input_value()).strip() != text:
        raise PageChanged(f"Ko-fi changed the text in the field “{name.replace('_', ' ')}”")


class Answers:
    """What Ko-fi answers to everything the page sends from now on. That its form is empty or gone proves nothing: it may
    also close when nothing was saved."""

    def __init__(self, web: Web) -> None:
        self.running: set[Request] = set()
        self.results: list[bool] = []
        self.signed_out = re.compile(str(web.table["signed_out_url"]), re.I)
        web.page.on("request", self._sent)
        web.page.on("requestfailed", lambda request: self._ended(request, False))
        web.page.on("response", self._answered)

    @property
    def good(self) -> bool:
        return bool(self.results) and all(self.results) and not self.running

    def _sent(self, request: Request) -> None:
        # Statistics go to /cdn-cgi/ or are pings, and they arrive whatever happens to the post.
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.resource_type != "ping" and SITE.match(request.url):
            self.running.add(request)

    def _answered(self, response: Response) -> None:
        self._ended(response.request, response.status < 400 and not self.signed_out.search(response.headers.get("location", "")))

    def _ended(self, request: Request, good: bool) -> None:
        if request in self.running:
            self.running.discard(request)
            self.results.append(good)


async def _send(
    web: Web, job: Job, own: str, press: Callable[[], Awaitable], done: Callable[[Answers], Awaitable[bool]], warnings: Iterable[str] = (),
) -> None:
    """Press the button and wait until Ko-fi confirms the post. ``own`` is what the user wrote."""
    firewall = web.locate("firewall").filter(visible=True)
    before = await firewall.all_inner_texts()  # older posts may contain these words too
    answers, clock = Answers(web), asyncio.get_running_loop().time
    job.commit(warnings)
    await press()
    start = clock()
    while clock() < start + WAIT or answers.running and clock() < start + job.patience:  # never close the page in the middle of an upload
        await web.page.wait_for_timeout(500)
        try:
            # The firewall of Ko-fi says "a lot of traffic" when it dislikes the text itself. Nothing was saved then.
            if not FIREWALL.search(own) and any(text not in before for text in await firewall.all_inner_texts()):
                raise Rejected("the firewall of Ko-fi refused the text", hint="This happens with command lines such as curl or wget. Remove them and try again.")
            if answers.signed_out.search(web.page.url):
                raise RuntimeError("Ko-fi signed out while the post was being sent")
            if await done(answers):
                return
        except PlaywrightError:
            pass  # the page is just changing
    raise RuntimeError("Ko-fi did not confirm the post")


def _tags(value) -> str:
    words = value if isinstance(value, list | tuple) else str(value or "").split(",")
    return ", ".join(word for word in (str(word).strip().lstrip("#") for word in words) if word)


def to_html(text: str) -> str:
    def marked(part: str) -> str:
        """Find the links first: < and > around them turn into letters that would become a part of the address."""
        done, at = "", 0
        for found in ADDRESS.finditer(part):
            address = html.escape(found[0], quote=False)
            done += f'{html.escape(part[at:found.start()], quote=False)}<a href="{address}">{address}</a>'
            at = found.end()
        return (done + html.escape(part[at:], quote=False)).replace("\n", "<br>")

    paragraphs = (part.strip() for part in re.split(r"\n\s*\n", text))
    return "".join(f"<p>{marked(part)}</p>" for part in paragraphs if part)


DRIVER = Driver(PLATFORM, publish)
