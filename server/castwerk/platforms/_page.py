"""What the website drivers have in common: counting like a browser, and understanding what a page says after the click."""

from __future__ import annotations

import re
from contextlib import suppress

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, Response

from ..web import Web

# An answer with one of these words names the reason of a refusal. “Something went wrong” or “this took too long” does not
# say whether the post arrived.
REFUSED = re.compile(
    r"duplicate|already (said|sent|posted)|you(.ve| have)? already|(?<!time )(?<!time)(?<!zeit)limit|"
    r"(?<!took )(?<!taking )too (many|long|short|large|big|often|fast)|shorter|"
    r"(not|n.t) (allowed|permitted|authorized|eligible)|forbidden|prohibited|can.t use this feature|block|locked|restrict|banned|suspended|disabled|"
    r"violat|against our|guidelines|community standards|spam|automated|"
    r"duplikat|doppelt|du hast .*bereits|bereits (gesagt|gesendet|gepostet)|zu (viele?|lang|kurz|groß|oft|schnell)\b|kürzer|"
    r"nicht (erlaubt|berechtigt|gestattet|zulässig)|unzulässig|verboten|gesperrt|(?<!zeit)beschränk|eingeschränkt|verst(o|ö)ß|gemeinschaftsstandards|"
    r"richtlinien|automatisiert",
    re.I,
)


def length(text: str) -> int:
    """Websites count the way JavaScript does: most emoji are 2."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def close_lists(text: str) -> str:
    """A hashtag or name at the end of a line leaves a list of suggestions open, which covers the button or swallows the
    line break. The space behind it closes the list."""
    return re.sub(r"([#@][^\s#@]+)$", r"\1 ", text, flags=re.M)


def listen(page: Page, wanted: re.Pattern, holding: str = "") -> list[dict]:
    """Collects from now on what the server answers to the request that creates the post, which has the word ``holding`` in it."""
    found: list[dict] = []

    async def read(response: Response) -> None:
        if response.request.method == "POST" and wanted.search(response.url):
            with suppress(PlaywrightError, ValueError):  # the page may be gone already, or it is no JSON
                body = await response.json()
                if isinstance(body, dict) and holding in (response.request.post_data or ""):
                    found.append(body)

    page.on("response", read)
    return found


def letters(text: str) -> str:
    return re.sub(r"\W+", "", text).casefold()


async def messages(web: Web, name: str, known: str = "") -> list[str]:
    """What the page says, without the ``letters`` that are ``known``: a preview repeats the text of the user, which may hold the same words."""
    try:
        texts = await web.locate(name).filter(visible=True).all_inner_texts()
    except PlaywrightError:  # the page is just changing
        return []
    return [" ".join(text.split())[:300] for text in texts if not known or letters(text) not in known]
