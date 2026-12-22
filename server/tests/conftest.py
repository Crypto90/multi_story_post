"""Test harness.

Drivers run against small replica pages that are served under the real addresses, so nothing ever leaves the
machine. A replica proves the logic of a driver, not that the live site still looks the same.
"""

from __future__ import annotations

import os
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from castwerk.config import Config
from castwerk.platforms.base import File, Job

REPLICAS = Path(__file__).parent / "replicas"
# Chromium opens connections ahead of time, before a page is replaced by its replica. Nothing may leave this machine.
NOWHERE = {name: "http://127.0.0.1:9" for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")}


@pytest.fixture
def config(tmp_path, monkeypatch):
    for name in ("CASTWERK_PASSWORD", "CASTWERK_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    return Config(data_dir=tmp_path / "data", web_dir=tmp_path / "web")


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True, timeout=60)


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    """Small real files: a picture in three shapes and a clip in two."""
    root = tmp_path_factory.mktemp("samples")
    for name, size in (("wide.jpg", "1280x720"), ("tall.jpg", "1080x1920"), ("square.png", "800x800")):
        _ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size}", "-frames:v", "1", str(root / name))
    for name, size in (("wide.mp4", "640x360"), ("tall.mp4", "360x640")):
        _ffmpeg(
            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30", "-f", "lavfi", "-i", "sine=440", "-t", "4",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(root / name),
        )
    return root


class FakeBrowsers:
    """Stands in for castwerk.browser.Browsers: one headless Chromium that only sees the replicas."""

    def __init__(self, pages: dict[str, str], cookies: list[dict] | None = None) -> None:
        self.pages = pages  # URL prefix -> replica file name, or "302:<address>"
        self.cookies = cookies or []
        self.requests: list[str] = []
        self.left_open: list[str] = []

    @asynccontextmanager
    async def attached(self, _account_id: int, keep_open: bool = False):
        async with async_playwright() as playwright:
            program = os.environ.get("CASTWERK_TEST_CHROMIUM") or None
            browser = await playwright.chromium.launch(executable_path=program, env={**os.environ, **NOWHERE})
            context = await browser.new_context(viewport={"width": 1360, "height": 900}, locale="en-US")
            context.set_default_timeout(8000)
            if self.cookies:
                await context.add_cookies(self.cookies)

            async def serve(route):
                url = route.request.url
                self.requests.append(f"{route.request.method} {url}")
                for prefix in sorted(self.pages, key=len, reverse=True):
                    if url.startswith(prefix):
                        answer = self.pages[prefix]
                        if answer.startswith("302:"):
                            # Playwright does not intercept real redirects, so the page redirects itself.
                            await route.fulfill(status=200, content_type="text/html", body=f"<script>location.replace({answer[4:]!r})</script>")
                        else:
                            await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=(REPLICAS / answer).read_text())
                        return
                await route.fulfill(status=404, body="not in the replica")

            await context.route("**/*", serve)
            try:
                yield context
            finally:
                if keep_open:
                    self.left_open = [page.url for page in context.pages if page.url != "about:blank"]
                await browser.close()


@pytest.fixture
def make_job(config):
    """Build a Job without a database. ``job.committed`` counts commits, ``job.lines`` holds the log."""

    def build(platform: str, post_type: str, text: str = "", files: tuple = (), mode: str = "auto", browsers=None, phone=None, **extra) -> Job:
        state = {"committed": 0}
        lines: list[str] = []
        job = Job(
            account={"id": 1, "platform": platform, "label": "Test", "handle": extra.pop("handle", ""), "options": {}},
            secrets=extra.pop("secrets", {}), post_type=post_type, text=text, title=extra.pop("title", ""), link=extra.pop("link", ""),
            options=extra.pop("options", {}),
            files=[f if isinstance(f, File) else File(Path(f), "video" if str(f).endswith(".mp4") else "image") for f in files],
            config=config, browsers=browsers, phone=phone, mode=mode,
            log=lambda message, level="info", shot="": lines.append(f"{level}: {message}"),
            _commit=lambda: state.update(committed=state["committed"] + 1),
            _uncommit=lambda: state.update(committed=0),
        )
        assert not extra, f"unknown arguments: {extra}"
        job.state, job.lines = state, lines
        return job

    return build
