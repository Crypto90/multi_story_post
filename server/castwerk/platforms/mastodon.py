"""Mastodon and compatible servers through their open interface: free, official, one token per account."""

from __future__ import annotations

import asyncio
import mimetypes
import re
import time
import uuid
from urllib.parse import urlsplit

import httpx

from ..media import MediaRule
from .base import Driver, DriverError, File, Job, NeedsLogin, Option, Platform, PostType, Rejected, Result, left_out, text_limit
from .bluesky import LANGUAGES, bare, graphemes
from .x import split_thread

LIMIT = 500
ALT = 1500
PAUSE = 3.0  # seconds between two looks at a video that is being processed
VIDEO_MINUTES = 30
VISIBLE = (("public", "Everyone"), ("unlisted", "Everyone, but not in timelines and search"), ("private", "Followers only"))


def weighted_length(text: str) -> int:
    """Mastodon counts a link as 23 and leaves out the server of a mention."""
    text = re.sub(r"https?://\S+", lambda found: "x" * 23 + found[0][len(bare(found[0])) :], text, flags=re.I)
    return graphemes(re.sub(r"(?<![\w/])(@\w+)@[\w.-]+\w", r"\1", text))


def longest_part(text: str) -> int:
    return max(weighted_length(part) for part in split_thread(text))


def final_parts(text: str, link: str) -> list[str]:
    """The posts of the thread as they are sent, the last one with the link."""
    parts = split_thread(text)
    if left_out(text, link):
        parts[-1] = f"{parts[-1]}\n{link}".strip()
    return parts


def measure(_type: str, text: str, link: str, options: dict) -> int:
    """The content warning stands above every part and counts there."""
    return max(weighted_length(part) for part in final_parts(text, link)) + graphemes(str(options.get("warning") or ""))


PLATFORM = Platform(
    key="mastodon",
    name="Mastodon",
    color="#6364ff",
    method="token",
    risk="low",
    risk_note="Open and free interface. A few servers have their own rules for scheduled posts, have a look at the About page of yours.",
    credentials=(
        Option("server", "Server", required=True, help="For example mastodon.social"),
        Option("token", "Access token", required=True),
    ),
    account_options=(
        Option("visibility", "Visible for", kind="select", default="public", choices=VISIBLE),
        Option("max_text", "Longest post", max_length=6, help=f"Empty: {LIMIT} characters. Enter the number of your server when it allows more."),
    ),
    setup_help=(
        "On your server: Preferences → Development → New application. Tick read:accounts, write:media and write:statuses,"
        " save, open the application again and copy “Your access token”."
    ),
    daily_limit=20,
    min_gap_minutes=5,
    text_length=longest_part,
    measure=measure,
    types=(
        PostType(
            key="post",
            label="Post or thread",
            rule=MediaRule(max_count=4, max_videos=1, mixed=False, image_mb=16, video_mb=99, image_format="keep"),
            max_text=LIMIT,
            alt_text="all",
            max_alt=ALT,
            note="Up to 4 images or one video. A line with only --- starts the next part of a thread, the media goes to the first part.",
            options=(
                Option("visibility", "Visible for", kind="select", choices=(("", "Setting of the account"), *VISIBLE)),
                Option("warning", "Content warning", max_length=200, help="Hides the post behind this line. It counts towards the length."),
                Option("sensitive", "Hide the media until it is clicked", kind="switch", default=False),
                Option("language", "Language of the text", kind="select", choices=LANGUAGES),
            ),
        ),
    ),
)


def _client(secrets: dict, timeout: httpx.Timeout | float) -> httpx.AsyncClient:
    server = secrets.get("server", "").strip()
    parts = urlsplit(server if "://" in server else f"https://{server.rsplit('@', 1)[-1]}")  # also takes @name@server
    if not parts.hostname or parts.scheme not in ("http", "https"):
        raise NeedsLogin("this is not the address of a Mastodon server")
    return httpx.AsyncClient(base_url=f"{parts.scheme}://{parts.netloc}", headers={"Authorization": f"Bearer {secrets.get('token', '').strip()}"}, timeout=timeout)


def _checked(reply: httpx.Response) -> dict:
    """The answer, or a DriverError when the server clearly said no."""
    try:
        data = reply.json()
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    code, why = reply.status_code, data.get("error") or reply.status_code
    if reply.is_success:
        return data
    if reply.has_redirect_location:
        raise NeedsLogin(f"the server has another address: {urlsplit(reply.headers['location']).hostname}")
    if code == 401:
        raise NeedsLogin("the server does not accept this access token")
    if code == 403:
        raise NeedsLogin(f"this access token may not do that: {why}", hint="The application needs read:accounts, write:media and write:statuses.")
    if code == 429:
        raise DriverError("the server wants a break, there were too many requests")
    if code >= 500:
        raise DriverError(f"the server is busy ({code})")
    if code == 413:
        raise Rejected("the file is too big for this server")
    raise Rejected(f"the server refused this: {why}")


async def _ask(client: httpx.AsyncClient, method: str, path: str, **more) -> httpx.Response:
    try:
        return await client.request(method, path, **more)
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise DriverError(f"{client.base_url.host} cannot be reached ({type(error).__name__})") from error


async def verify(secrets: dict, _options: dict) -> str:
    async with _client(secrets, 20) as client:
        me = _checked(await _ask(client, "GET", "/api/v1/accounts/verify_credentials"))
        if not me.get("username"):
            raise DriverError("there is no Mastodon server at this address")
        return f"@{me['username']}@{client.base_url.host}"


async def _server(client: httpx.AsyncClient) -> tuple[dict, bool]:
    """Return the limits of this server and whether it is a real Mastodon."""
    reply = await _ask(client, "GET", "/api/v2/instance")
    busy = reply.status_code == 429 or reply.status_code >= 500
    about = _checked(reply) if reply.is_success or busy else {}  # some compatible servers only know the old address
    return about.get("configuration") or {}, "mastodon" in str(about.get("source_url", ""))


async def _upload(client: httpx.AsyncClient, file: File, limits: dict) -> str:
    size, top = file.path.stat().st_size, limits.get(f"{file.kind}_size_limit")
    if top and size > top:
        raise Rejected(f"this server takes {file.kind}s up to {top // 1_000_000} MB")
    with file.path.open("rb") as handle:
        kind = mimetypes.guess_type(file.path.name)[0] or "application/octet-stream"
        files = {"file": (file.path.name, handle, kind)}
        reply = await _ask(client, "POST", "/api/v2/media", files=files, data={"description": file.alt[: limits.get("description_limit") or ALT]} if file.alt else None)
    number, end = _checked(reply)["id"], time.monotonic() + VIDEO_MINUTES * 60
    while reply.status_code in (202, 206):  # still being processed, a post cannot use it yet
        if time.monotonic() > end:
            raise DriverError("the server did not finish processing the video")
        await asyncio.sleep(PAUSE)
        reply = await _ask(client, "GET", f"/api/v1/media/{number}")
        _checked(reply)
    return number


async def _create(client: httpx.AsyncClient, status: dict, real: bool) -> dict:
    """Publish one post. DriverError: it certainly does not exist. RuntimeError: nobody knows.

    Mastodon promises that a second request with the same key returns the first post instead of a new one. So an
    answer that got lost can be asked for again, but only where the server really is a Mastodon.
    """
    key = str(uuid.uuid4())
    for again in (False, True) if real else (False,):
        if again:
            await asyncio.sleep(PAUSE)
        try:
            reply = await client.post("/api/v1/statuses", json=status, headers={"Idempotency-Key": key})
            if reply.is_success or reply.status_code < 500 and not again:
                return _checked(reply)
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            if not again:
                raise DriverError(f"{client.base_url.host} cannot be reached") from error
        except httpx.HTTPError:
            pass
    raise RuntimeError("the server did not confirm the post")


async def publish(job: Job) -> Result:
    parts = final_parts(job.text, job.link)
    if len(job.files) > 1 and any(file.kind == "video" for file in job.files):
        raise Rejected("a post on Mastodon takes either images or one video")
    common = {"visibility": job.option("visibility", "public"), "sensitive": bool(job.option("sensitive", False))}
    if job.option("warning"):
        common["spoiler_text"] = job.option("warning")
    if job.option("language"):
        common["language"] = job.option("language")
    url, last, warnings = "", "", []
    async with _client(job.secrets, httpx.Timeout(30, read=300, write=300)) as client:
        limits, real = await _server(client)
        top = (limits.get("statuses") or {}).get("max_characters") or text_limit(LIMIT, job.options)
        if measure(job.post_type, job.text, job.link, job.options) > top:
            raise Rejected(f"with the link and the content warning the text is longer than the {top} characters of this server")
        media = [await _upload(client, file, limits.get("media_attachments") or {}) for file in job.files]
        job.commit()
        for number, part in enumerate(parts):
            status = {**common, "status": part, **({"in_reply_to_id": last} if number else {"media_ids": media} if media else {})}
            try:
                answer = await _create(client, status, real)
            except (DriverError, RuntimeError) as error:
                if number:
                    warnings.append(f"Only the first {number} of {len(parts)} parts are online for certain ({error}).")
                    break
                if isinstance(error, DriverError) and not isinstance(error, Rejected):
                    job.uncommit()
                raise
            last = answer["id"]
            url = url or answer.get("url") or answer.get("uri") or ""
    return Result(url, warnings)


DRIVER = Driver(PLATFORM, publish, verify)
