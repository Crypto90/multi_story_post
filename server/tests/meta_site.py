"""Shared by the tests of Instagram, Facebook and Threads: replicas plus a server that answers their requests."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from conftest import FakeBrowsers

from castwerk.compose import check_target


class Library:
    """Stands in for the database: a media library with one photo (1) and one clip (2)."""

    @staticmethod
    def one(_query, number):
        return {"id": number, "name": "a", "kind": "video" if number == 2 else "image", "width": 1080, "height": 1350, "duration": 9 if number == 2 else 0, "size": 1000}


def check(platform: str, post_type: str, options=None, account=None, media=(), **post) -> dict:
    """What the editor says about a post."""
    account = {"id": 1, "platform": platform, "status": "connected", "options": account or {}}
    return check_target(Library, {"title": "", "text": "Hi", "link": "", "media": list(media), **post}, account, post_type, options or {})


class Site(FakeBrowsers):
    """``answers`` maps the start of a path to (status, body) pairs. They are used up in order, the last one stays.

    A third value lets the server think for some seconds, and the status 0 breaks the connection off.
    """

    def __init__(self, pages, answers=None, scene: str = "", domain: str = "", cookies=(), profiles=None) -> None:
        cookies = [{"name": name, "value": value, "domain": domain, "path": "/"} for name, value in cookies]
        if scene:  # tells the replica which popups and problems to show
            cookies.append({"name": "scene", "value": scene, "domain": domain, "path": "/"})
        super().__init__(pages, cookies)
        self.answers = {path: list(replies) for path, replies in (answers or {}).items()}
        self.posted: list[tuple[str, str]] = []
        self.profiles = profiles

    def profile(self, account_id: int):
        return self.profiles / str(account_id)

    @asynccontextmanager
    async def attached(self, account_id: int, keep_open: bool = False):
        async with super().attached(account_id, keep_open) as context:
            await context.route(re.compile(r"/api/"), self._answer)
            yield context

    async def _answer(self, route) -> None:
        path = urlsplit(route.request.url).path
        self.posted.append((path, route.request.post_data or ""))
        for prefix, replies in self.answers.items():
            if path.startswith(prefix):
                await self._reply(route, *(replies.pop(0) if len(replies) > 1 else replies[0]))
                return
        await route.fulfill(status=404, body="{}")

    @staticmethod
    async def _reply(route, status: int, body: dict | str = "", seconds: float = 0) -> None:
        await asyncio.sleep(seconds)
        if not status:
            await route.abort("connectionreset")
            return
        await route.fulfill(status=status, content_type="application/json", body=body if isinstance(body, str) else json.dumps(body))

    def sent(self, prefix: str) -> list[dict]:
        """What the replica sent when its button was pressed."""
        return [json.loads(data) for path, data in self.posted if path.startswith(prefix)]
