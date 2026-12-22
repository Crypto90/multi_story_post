"""The toolkit of the browser drivers, and how the real browsers are started."""

import asyncio
import os

import pytest
from conftest import NOWHERE
from playwright.async_api import async_playwright

from castwerk import browser as browser_module
from castwerk.browser import BrowserError, Browsers
from castwerk.platforms.base import NeedsHuman, PageChanged
from castwerk.web import BAD_FILE, FILE_FAILED, Web, _whole

PAGE = """
<input id=title maxlength=300><textarea id=area></textarea><input id=short maxlength=10>
<div id=editor contenteditable style="min-height:40px"></div>
<script>
  let limit = 0
  editor.addEventListener('input', () => { if (limit && editor.innerText.length > limit) editor.innerText = editor.innerText.slice(0, limit) })
</script>
"""


@pytest.fixture
async def web(make_job, monkeypatch):
    job = make_job("x", "post")
    monkeypatch.setattr("castwerk.web.selectors", lambda *_: {"title": "#title", "area": "#area", "short": "#short", "editor": "#editor"})
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch(executable_path=os.environ.get("CASTWERK_TEST_CHROMIUM") or None, env={**os.environ, **NOWHERE})
        page = await chromium.new_page()
        yield Web(page, job)
        await chromium.close()


@pytest.mark.parametrize("name", ["title", "area", "editor"])
async def test_a_text_arrives(web, name):
    await web.page.set_content(PAGE)
    await web.fill(name, "Heute live 🎮 https://example.com #ad")
    assert "https://example.com #ad" in await web.page.evaluate(f"{name}.value ?? {name}.innerText")


async def test_a_text_that_is_cut_off_stops_the_post(web):
    """Otherwise it would go out without its end, where the discount code and the #ad mark are."""
    await web.page.set_content(PAGE)
    with pytest.raises(PageChanged, match="short"):
        await web.fill("short", "Code SAVE20 #ad")
    await web.page.evaluate("limit = 30")
    with pytest.raises(PageChanged, match="whole text"):
        await web.fill("editor", "A long story with a surprising end #ad")


KEEPS_ITS_TEXT = """
  editor.addEventListener('keydown', e => {
    if (e.ctrlKey || e.key == 'Delete') { e.preventDefault(); getSelection().selectAllChildren(editor); getSelection().collapseToEnd() }
  })
"""


@pytest.mark.parametrize(("draft", "words"), [("Old draft. ", "did not arrive"), ("Heute live um acht", "more than the text")])
async def test_an_old_draft_never_goes_out_with_the_post(web, draft, words):
    """Sites restore drafts. If it cannot be removed, the post has to stop."""
    await web.page.set_content(PAGE)
    await web.page.evaluate(f"editor.innerText = '{draft}';{KEEPS_ITS_TEXT}")
    with pytest.raises(PageChanged, match=words):
        await web.fill("editor", "Heute live um acht")


@pytest.mark.parametrize("text", ["🎉🎉🎉", "👀", "...", "Hi"])
async def test_an_editor_that_takes_nothing(web, text):
    await web.page.set_content(PAGE)
    await web.page.evaluate("editor.addEventListener('input', () => editor.innerText = '')")
    with pytest.raises(PageChanged, match="did not arrive"):
        await web.fill("editor", text)


async def test_emoji_that_become_pictures(web):
    await web.page.set_content(PAGE)
    await web.page.evaluate("""editor.addEventListener('input', () => {
      if (editor.innerText.includes('🎉')) editor.innerHTML = editor.innerText.replaceAll('🎉', '<img alt=party>')
    })""")
    await web.fill("editor", "🎉🎉")
    await web.fill("editor", "🎉 Heute live 🎉")
    assert await web.page.evaluate("editor.querySelectorAll('img').length") == 2


async def test_a_cut_text_with_the_same_link_at_both_ends(web):
    link = "https://twitch.tv/example_name"
    text = f"LIVE NOW {link} " + "word " * 60 + f"Use code SAVE20, this is an #ad {link}"
    await web.page.set_content(PAGE)
    await web.page.evaluate(f"limit = {len(text) - 35}; area.maxLength = limit")
    for name in ("area", "editor"):
        with pytest.raises(PageChanged):
            await web.fill(name, text)


@pytest.mark.parametrize(("got", "wanted", "whole"), [
    ("Old draft. Hi there", "Hi there", False), ("Hi there Hi there Hi there", "Hi there", False), ("Hi there, now live", "Hi there, now live", True),
    ("Hi there", "Hi 🎮 there 🎉", True), ("", "🎉", True), ("Eins\n\nzwei", "Eins\nzwei", True), ("Hello", "Hello, world", False), ("", "Hello", False),
])
def test_whole(got, wanted, whole):
    assert _whole(got, wanted) == whole


async def test_a_post_about_captchas_is_no_captcha(web):
    """The account would be marked as signed out because of the words of the user."""
    await web.page.set_content(PAGE)
    await web.page.evaluate("editor.innerText = 'My captcha speedrun, very suspicious'")
    await web.explain(PageChanged("no button"))
    await web.page.set_content(PAGE + "<p>Please solve this captcha")
    with pytest.raises(NeedsHuman):
        await web.explain(PageChanged("no button"))


# ---------------------------------------------------------------- the sandbox


@pytest.fixture
def machine(config, monkeypatch, tmp_path):
    """Browsers whose Xvnc and Chromium are small scripts. ``calls`` tells how Chromium was started."""
    calls = tmp_path / "calls"
    calls.touch()
    program = tmp_path / "chromium"
    config.chromium = str(program)
    browsers = Browsers(config)
    monkeypatch.setattr(browsers, "available", lambda: True)

    async def screen(*_args):
        return []

    monkeypatch.setattr(browsers, "_start_screen", screen)

    def behave(script: str) -> None:
        program.write_text(f"#!/bin/sh\necho \"$*\" >> {calls}\n{script}\n")
        program.chmod(0o755)

    browsers.behave, browsers.calls = behave, lambda: ["--no-sandbox" in line for line in calls.read_text().splitlines()]
    return browsers


async def test_a_slow_start_does_not_switch_the_sandbox_off(machine, monkeypatch):
    machine.behave("sleep 30")
    real = asyncio.sleep
    monkeypatch.setattr(browser_module.asyncio, "sleep", lambda seconds: real(seconds / 50))
    with pytest.raises(BrowserError, match="too long"):
        await machine._start(1, [], debug=True)
    assert machine.calls() == [False] and machine.sandboxed is None and not machine.sessions


async def test_without_a_sandbox_only_where_it_is_not_allowed(machine, caplog):
    machine.behave('case "$*" in *--no-sandbox*) sleep 30;; *) exit 1;; esac')
    session = await machine._start(1, [], debug=False)
    assert machine.calls() == [False, True] and machine.sandboxed is False and "sandbox" in caplog.text
    for process in session.processes:
        await machine._kill(process, 1)


async def test_no_browser_at_all(machine):
    machine.behave("exit 1")
    with pytest.raises(BrowserError, match="did not start"):
        await machine._start(1, [], debug=False)
    assert machine.sandboxed is None


def test_what_counts_as_a_failed_file():
    """Too broad, and a harmless notice stops the post. Too narrow, and it goes out without one of its pictures."""
    for words in (
        "tall.jpg: file type not supported", "Konnte bild.jpg nicht hochladen", "tall.jpg couldn't be uploaded", "Upload failed", "We can't process this video",
        "Diese Datei ist zu groß", "Das Bild konnte nicht hochgeladen werden", "Hochladen fehlgeschlagen",
    ):
        assert FILE_FAILED.search(words), words
    for words in (
        "Your video hasn't finished uploading yet.", "This post can't be boosted.", "Your video is not public yet, it is still being checked.", "Uploading 3 of 5",
        "Das Video wurde noch nicht vollständig hochgeladen", "Bitte diese Seite nicht schließen", "Your photos are ready. Do not forget to describe them.",
    ):
        assert not FILE_FAILED.search(words), words
    assert BAD_FILE.search("This file is not supported") and not BAD_FILE.search("Upload failed. Try again or contact support for more information.")
