"""Bluesky through the open AT Protocol: free, official, no app registration, only an app password."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import secrets as random
import socket
import tempfile
import time
import unicodedata
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from ..media import IMAGE_TYPES, MB, MediaError, MediaRule, probe, thumbnail
from .base import Driver, DriverError, File, Job, NeedsLogin, Option, Platform, PostType, Rejected, Result, left_out
from .x import split_thread

HOME = "https://bsky.social"
VIDEO = "https://video.bsky.app"
LIMIT = 300
POST = "app.bsky.feed.post"
PAUSE = 2.0  # seconds between two looks at a video that is being processed
VIDEO_MINUTES = 30
PAGE_LIMIT = 2 * MB
THUMB_LIMIT = 1_000_000

ENDINGS = (
    "com|net|org|info|de|at|ch|eu|uk|fr|it|es|nl|be|pl|se|dk|no|cz|us|ca|tv|io|gg|me|app|dev|ai|co|live|stream|video|games|shop|store|"
    "blog|news|social|space|online|site|website|page|link|click|xyz|art|fm|to|ly"
)
# The ending has to be in small letters, so that a forgotten space ("Hallo.Es geht los") is no link to hallo.es.
LINK = re.compile(rf"(?<![^\s(])(?:(?i:https?)://\S+|(?:[A-Za-z0-9-]+\.)+(?:{ENDINGS})\b(?:[:/?#]\S*)?)")
MENTION = re.compile(r"(?<![^\s(])@((?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*[a-z0-9])", re.I)
TAG = re.compile("(?<!\\S)[#＃](?!\ufe0f)([^\\s\u00ad\u2060\u200a-\u200d\u20e2]+)")
LANGUAGES = (
    ("", "Not stated"), ("de", "German"), ("en", "English"), ("fr", "French"), ("es", "Spanish"), ("it", "Italian"), ("pt", "Portuguese"),
    ("nl", "Dutch"), ("pl", "Polish"), ("tr", "Turkish"), ("ru", "Russian"), ("uk", "Ukrainian"), ("ja", "Japanese"), ("ko", "Korean"),
)


# ---------------------------------------------------------------- text


def graphemes(text: str) -> int:
    """Characters the way a reader counts them: a flag, an emoji family or a letter with accents is one.

    The full Unicode rules need a big table. This covers everything people write in posts.
    """
    count, flags, before = 0, 0, "\n"
    for char in text:
        flags = flags + 1 if "\U0001f1e6" <= char <= "\U0001f1ff" else 0
        extends = (
            unicodedata.category(char) in ("Mn", "Me", "Mc") or char in "\u200c\u200d"
            or "\U0001f3fb" <= char <= "\U0001f3ff" or "\U000e0020" <= char <= "\U000e007f"
            or before == "\u200d" and (unicodedata.category(char) == "So" or char >= "\U0001f000")
            or flags and flags % 2 == 0
            or "\u1160" <= char <= "\u11ff" and ("\u1100" <= before <= "\u11ff" or "\uac00" <= before <= "\ud7a3")  # Korean syllables in pieces
        )
        if not (extends and before not in "\r\n" or before + char == "\r\n"):
            count += 1
        before = char
    return count


def _short(address: str) -> str:
    """Shorten a link like the Bluesky app does. The complete address stays behind the text."""
    found = re.match(r"https?://([^/?#]+)(.*)", address, re.I | re.S)
    if not found:
        return address
    host, path = found[1], "" if found[2] == "/" else found[2]
    return host + (path if len(path) <= 15 else f"{path[:13]}...")


def bare(address: str) -> str:
    """Without the punctuation of the sentence around it."""
    address = address.rstrip(".,;:!?'\"”“»«*")
    return address[:-1] if address.endswith(")") and "(" not in address else address


def rich(text: str) -> tuple[str, list[tuple[int, int, str]]]:
    """Return the text as it is shown and where its links are: (start, end, address)."""
    shown, links, position = "", [], 0
    for found in LINK.finditer(text):
        address = bare(found[0])
        if address.lower() in ("http", "https", "http://", "https://", "http:/", "https:/"):
            continue
        shown += text[position:found.start()]
        label = _short(address)
        links.append((len(shown), len(shown) + len(label), address if re.match("https?://", address, re.I) else f"https://{address}"))
        shown += label
        position = found.start() + len(address)
    return shown + text[position:], links


def longest(parts: list[str]) -> int:
    """Bluesky also has a limit of 3000 bytes, which only long emoji ever reach."""
    shown = [rich(part)[0] for part in parts]
    return max(max(graphemes(part), -(-len(part.encode(errors="replace")) // 10)) for part in shown)


def text_length(text: str) -> int:
    return longest(split_thread(text))


def final_parts(text: str, link: str, files: bool) -> tuple[list[str], str]:
    """The posts of the thread as they are sent, and the link for the card below the last one. A post has either files or a card."""
    parts, link = split_thread(text), left_out(text, link)
    if link and "://" not in link:
        link = f"https://{link}"
    if link and files and len(parts) == 1:
        return [f"{parts[0]}\n{link}".strip()], ""
    return parts, link


def measure(_type: str, text: str, link: str, options: dict) -> int:
    return longest(final_parts(text, link, bool(options.get("media")))[0])


PLATFORM = Platform(
    key="bluesky",
    name="Bluesky",
    color="#0085ff",
    method="token",
    risk="low",
    risk_note="Open and free interface. Bluesky allows posting to your own account with an app password.",
    credentials=(
        Option("handle", "Handle", required=True, help="For example name.bsky.social"),
        Option("password", "App password", required=True, help="Looks like abcd-efgh-ijkl-mnop. Not your normal password."),
        Option("server", "Server", help="Only if your account is not at bsky.social."),
    ),
    setup_help="Bluesky: Settings → Privacy and security → App passwords → Add app password.",
    daily_limit=25,
    min_gap_minutes=2,
    text_length=text_length,
    measure=measure,
    types=(
        PostType(
            key="post",
            label="Post or thread",
            rule=MediaRule(max_count=10, max_videos=1, mixed=False, image_mb=1.9, video_mb=286, max_seconds=600, image_format="keep"),
            max_text=LIMIT,
            alt_text="all",
            max_alt=0,
            note="Up to 10 images or one video. A line with only --- starts the next part of a thread, the media goes to the first part.",
            options=(
                Option("language", "Language of the text", kind="select", choices=LANGUAGES, help="Shows the post to people who read this language."),
                Option(
                    "content_warning", "Content warning", kind="select",
                    choices=(("", "None"), ("sexual", "Suggestive"), ("nudity", "Nudity"), ("porn", "Adult"), ("graphic-media", "Violence or gore")),
                ),
            ),
        ),
    ),
)


# ---------------------------------------------------------------- server


@dataclass
class Session:
    client: httpx.AsyncClient
    server: str  # the server that really holds the account
    token: str
    did: str
    handle: str

    @property
    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    async def get(self, name: str, **params) -> dict:
        return _checked(await _ask(self.client, "GET", f"{self.server}/xrpc/{name}", params=params, headers=self.headers))

    async def service_token(self, audience: str, method: str) -> str:
        """A short-lived key for the video service."""
        return (await self.get("com.atproto.server.getServiceAuth", aud=audience, lxm=method, exp=int(time.time()) + 1800))["token"]

    async def upload(self, data: bytes, mime: str) -> dict:
        address = f"{self.server}/xrpc/com.atproto.repo.uploadBlob"
        return _checked(await _ask(self.client, "POST", address, content=data, headers={**self.headers, "Content-Type": mime}))["blob"]


async def _ask(client: httpx.AsyncClient, method: str, address: str, **more) -> httpx.Response:
    try:
        return await client.request(method, address, **more)
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise DriverError(f"{urlsplit(address).hostname} cannot be reached ({type(error).__name__})") from error


def _json(reply: httpx.Response) -> dict:
    try:
        data = reply.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _checked(reply: httpx.Response) -> dict:
    data, code = _json(reply), reply.status_code
    if reply.is_success:
        return data
    error, why = str(data.get("error", "")), data.get("message") or data.get("error") or code
    if error == "AuthFactorTokenRequired":
        raise NeedsLogin("Bluesky wants a code by mail: enter an app password, not your normal password")
    if error.startswith("Account"):
        raise NeedsLogin(f"Bluesky has closed this account: {why}")
    if error == "ExpiredToken":
        raise DriverError("the sign-in at Bluesky ran out in between")
    if code == 401:
        raise NeedsLogin("Bluesky does not accept this handle and app password")
    if code == 429:
        raise DriverError("Bluesky wants a break, there were too many requests")
    if code >= 500:
        raise DriverError(f"Bluesky is busy ({code})")
    raise Rejected(f"Bluesky refused this: {why}")


async def _login(client: httpx.AsyncClient, secrets: dict) -> Session:
    # Copied handles often carry invisible direction marks.
    name = "".join(c for c in secrets.get("handle", "") if c.isprintable()).strip().lstrip("@").lower()
    if name and "." not in name and not name.startswith("did:"):
        name += ".bsky.social"
    server = secrets.get("server", "").strip().rstrip("/") or HOME
    if "://" not in server:
        server = f"https://{server}"
    login = {"identifier": name, "password": secrets.get("password", "").strip()}
    data = _checked(await _ask(client, "POST", f"{server}/xrpc/com.atproto.server.createSession", json=login))
    if not data.get("accessJwt"):
        raise NeedsLogin("there is no Bluesky server at this address")
    if data.get("active") is False:
        raise NeedsLogin(f"this Bluesky account is {data.get('status') or 'not active'}")
    for service in (data.get("didDoc") or {}).get("service", []):
        if str(service.get("id", "")).endswith("#atproto_pds") and str(service.get("serviceEndpoint", "")).startswith("https://"):
            server = service["serviceEndpoint"].rstrip("/")
    return Session(client, server, data["accessJwt"], data["did"], data.get("handle", name))


async def verify(secrets: dict, _options: dict) -> str:
    async with httpx.AsyncClient(timeout=20) as client:
        return f"@{(await _login(client, secrets)).handle}"


# ---------------------------------------------------------------- media


async def _shape(file: File) -> dict:
    info = await probe(file.path)
    return {"width": info["width"], "height": info["height"]}


async def _images(session: Session, files: list[File]) -> dict:
    items = [
        {
            "image": await session.upload(file.path.read_bytes(), IMAGE_TYPES.get(file.path.suffix.lower(), "image/jpeg")),
            "alt": file.alt, "aspectRatio": await _shape(file),
        }
        for file in files
    ]
    if len(items) <= 4:
        return {"$type": "app.bsky.embed.images", "images": items}
    return {"$type": "app.bsky.embed.gallery", "items": [{"$type": "app.bsky.embed.gallery#image", **item} for item in items]}


async def _chunks(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as handle:
        while chunk := handle.read(MB):
            yield chunk


def _status(reply: httpx.Response) -> dict:
    data = _json(reply)
    return data.get("jobStatus") or data


async def _video(session: Session, file: File, job: Job) -> dict:
    """The video service prepares the video and stores it in the account. Nothing is public until the post exists."""
    token = await session.service_token("did:web:video.bsky.app", "app.bsky.video.getUploadLimits")
    limits = _json(await _ask(session.client, "GET", f"{VIDEO}/xrpc/app.bsky.video.getUploadLimits", headers={"Authorization": f"Bearer {token}"}))
    if limits.get("canUpload") is False:
        raise DriverError(f"Bluesky takes no video from this account right now: {limits.get('message') or 'the limit of today is reached'}")
    token = await session.service_token(f"did:web:{urlsplit(session.server).hostname}", "com.atproto.repo.uploadBlob")
    reply = await _ask(
        session.client, "POST", f"{VIDEO}/xrpc/app.bsky.video.uploadVideo", params={"did": session.did, "name": f"{random.token_hex(6)}.mp4"},
        content=_chunks(file.path), headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4", "Content-Length": str(file.path.stat().st_size)},
    )
    status = _status(reply)
    if not status.get("jobId"):  # a video that was sent before is an error too, but one that names the finished job
        kind = Rejected if 400 <= reply.status_code < 500 and reply.status_code != 429 else DriverError
        raise kind(f"Bluesky did not take the video: {status.get('message') or status.get('error') or reply.status_code}")
    job.log("The video is uploaded, Bluesky is processing it")
    number, end = status["jobId"], time.monotonic() + VIDEO_MINUTES * 60
    while not status.get("blob"):
        if status.get("state") == "JOB_STATE_FAILED":
            raise Rejected(f"Bluesky could not use the video: {status.get('message') or status.get('error') or 'no reason given'}")
        if time.monotonic() > end:
            raise DriverError("Bluesky did not finish processing the video")
        await asyncio.sleep(PAUSE)
        try:
            status = _status(await _ask(session.client, "GET", f"{VIDEO}/xrpc/app.bsky.video.getJobStatus", params={"jobId": number}))
        except DriverError:
            status = {}  # one lost question does not matter, ask again
    return {"$type": "app.bsky.embed.video", "video": status["blob"], "aspectRatio": await _shape(file), **({"alt": file.alt} if file.alt else {})}


# ---------------------------------------------------------------- link card


class NoPreview(Exception):
    """The page of a link cannot or must not be loaded."""


# Older versions of the HTML parser answer some broken pages with an AssertionError.
NO_PAGE = (NoPreview, httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError, AssertionError)


class _Head(HTMLParser):
    """Collects the title and the meta entries of a page."""

    def __init__(self, page: str) -> None:
        super().__init__()
        self.meta: dict[str, str] = {}
        self.in_title = False
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self.in_title = tag == "title" and "title" not in self.meta
        if tag == "meta":
            values = dict(attrs)
            name = (values.get("property") or values.get("name") or "").lower()
            if name and values.get("content"):
                self.meta.setdefault(name, values["content"])

    def handle_endtag(self, _tag: str) -> None:
        self.in_title = False

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.meta["title"] = self.meta.get("title", "") + data

    def first(self, *names: str, length: int = 300) -> str:
        return next((" ".join(self.meta[name].split())[:length] for name in names if self.meta.get(name, "").strip()), "")


def _is_public(number: str) -> bool:
    address = ipaddress.ip_address(number.partition("%")[0])
    if address.version == 6 and (address.ipv4_mapped or address.sixtofour or address.teredo or address in ipaddress.ip_network("64:ff9b::/96")):
        return False  # an IPv4 address in disguise
    return address.is_global and not address.is_multicast


async def _public_address(host: str, port: int) -> str:
    try:
        rows = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        raise NoPreview("the address does not exist") from error
    numbers = [row[4][0] for row in rows]
    if not numbers or not all(map(_is_public, numbers)):
        raise NoPreview("the address leads into a private network")
    return min(numbers, key=lambda number: ":" in number)  # IPv4 first, containers often have no IPv6


async def _load(address: str) -> tuple[httpx.URL, httpx.Headers, bytes]:
    """Load at most PAGE_LIMIT bytes of a public page.

    Every step is resolved first and then called by its number. So neither a redirect nor a DNS server that
    changes its mind can lead Castwerk into the home network.
    """
    url = httpx.URL(address)
    # A proxy from the environment would connect to the number without knowing the name for the certificate.
    async with asyncio.timeout(12), httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
        for _ in range(6):
            host = url.raw_host.decode()
            if url.scheme not in ("http", "https") or not host:
                raise NoPreview("only web addresses have a preview")
            number = await _public_address(host, url.port or (443 if url.scheme == "https" else 80))
            async with client.stream(
                "GET", url.copy_with(host=number, username="", password=""), extensions={"sni_hostname": host},
                headers={"Host": url.netloc.decode(), "Accept": "text/html,image/*;q=0.9", "Accept-Encoding": "identity"},
            ) as reply:
                if reply.has_redirect_location:
                    url = url.join(reply.headers["location"])
                    continue
                if not reply.is_success:
                    raise NoPreview(f"the page answered with {reply.status_code}")
                body = b""
                async for chunk in reply.aiter_bytes():
                    body += chunk
                    if len(body) >= PAGE_LIMIT:
                        break
                return url, reply.headers, body[:PAGE_LIMIT]
    raise NoPreview("the page redirects too often")


async def _card_image(session: Session, address: str) -> dict | None:
    data = (await _load(address))[2]
    # Only what really is a picture may reach ffmpeg: it would also open playlists that point somewhere else.
    kinds = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n", "image/png"), (b"RIFF", "image/webp"))
    mime = next((mime for start, mime in kinds if data.startswith(start)), "")
    if not mime or mime == "image/webp" and data[8:12] != b"WEBP" or len(data) >= PAGE_LIMIT:
        return None
    if len(data) > THUMB_LIMIT:
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder, "source"), Path(folder, "small.jpg")
            source.write_bytes(data)
            await thumbnail(source, target, "image")
            data, mime = target.read_bytes(), "image/jpeg"
    return await session.upload(data, mime)


async def _card(session: Session, address: str) -> dict:
    """The preview of a link. Bluesky leaves loading the page to the one who posts."""
    final, headers, body = await _load(address)
    if "html" not in headers.get("content-type", "html"):
        raise NoPreview("this is not a web page")
    charset = re.search(r"charset=[\"']?([\w-]+)", headers.get("content-type", "") + body[:2048].decode("ascii", "ignore"), re.I)
    try:
        page = body.decode(charset[1] if charset else "utf-8", "replace")
    except LookupError:
        page = body.decode("utf-8", "replace")
    head = await asyncio.to_thread(_Head, page)
    card = {
        "uri": address, "title": head.first("og:title", "twitter:title", "title") or _short(address),
        "description": head.first("og:description", "twitter:description", "description"),
    }
    if image := head.first("og:image", "og:image:url", "twitter:image", length=2000):
        try:
            if thumb := await _card_image(session, str(final.join(image))):
                card["thumb"] = thumb
        except (*NO_PAGE, DriverError, MediaError):
            pass  # a card without a picture is fine
    return card


# ---------------------------------------------------------------- post


async def _facets(session: Session, text: str, links: list[tuple[int, int, str]], warnings: list[str]) -> list[dict]:
    """Links, mentions and hashtags. Bluesky counts their position in bytes, not in characters."""
    marks = [(start, end, {"$type": "app.bsky.richtext.facet#link", "uri": address}) for start, end, address in links]
    for found in MENTION.finditer(text):
        try:
            did = (await session.get("com.atproto.identity.resolveHandle", handle=found[1].lower())).get("did")
        except DriverError:
            did = None
        if did:
            marks.append((found.start(), found.end(), {"$type": "app.bsky.richtext.facet#mention", "did": did}))
        else:
            warnings.append(f"{found[0]} was not found on Bluesky and stays normal text.")
    for found in TAG.finditer(text):
        tag = found[1]
        while tag and unicodedata.category(tag[-1]).startswith("P"):
            tag = tag[:-1]
        if any(not c.isdigit() and not unicodedata.category(c).startswith("P") for c in tag) and graphemes(tag) <= 64:
            marks.append((found.start(), found.start() + 1 + len(tag), {"$type": "app.bsky.richtext.facet#tag", "tag": tag}))
    return [
        {"index": {"byteStart": len(text[:start].encode()), "byteEnd": len(text[:end].encode())}, "features": [feature]}
        for start, end, feature in sorted(marks, key=lambda mark: mark[0])
    ]


def _new_key() -> str:
    """A record key as the protocol wants it: the time in microseconds plus ten random bits."""
    number = time.time_ns() // 1000 << 10 | random.randbelow(1024)
    return "".join("234567abcdefghijklmnopqrstuvwxyz"[number >> shift & 31] for shift in range(60, -1, -5))


async def _create(session: Session, record: dict) -> dict:
    """Publish one post. DriverError: it certainly does not exist. RuntimeError: nobody knows."""
    place = {"repo": session.did, "collection": POST, "rkey": _new_key()}
    reply = None
    try:
        reply = await session.client.post(f"{session.server}/xrpc/com.atproto.repo.createRecord", json={**place, "record": record}, headers=session.headers)
    except (httpx.ConnectError, httpx.ConnectTimeout) as error:
        raise DriverError("Bluesky cannot be reached") from error
    except httpx.HTTPError:
        pass
    if reply is not None and reply.status_code < 500:
        return _checked(reply)
    # The answer got lost. The key is our own, so the server can be asked whether the post is there.
    await asyncio.sleep(PAUSE)
    try:
        found = await session.get("com.atproto.repo.getRecord", **place)
    except DriverError:
        found = {}
    if found.get("cid"):
        return found
    raise RuntimeError("Bluesky did not confirm the post")


async def _records(session: Session, job: Job, parts: list[str], link: str, warnings: list[str]) -> list[dict]:
    """Everything that has to be uploaded or looked up, so that only the posts themselves are left to send."""
    videos = [file for file in job.files if file.kind == "video"]
    records, now = [], datetime.now(timezone.utc)
    for number, part in enumerate(parts):
        text, links = rich(part)
        # Two posts of the same moment would have no order.
        created = (now + timedelta(milliseconds=number)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        record = {"$type": POST, "text": text, "createdAt": created}
        if facets := await _facets(session, text, links, warnings):
            record["facets"] = facets
        if job.option("language"):
            record["langs"] = [job.option("language")]
        if job.option("content_warning"):
            record["labels"] = {"$type": "com.atproto.label.defs#selfLabels", "values": [{"val": job.option("content_warning")}]}
        own = link if number == len(parts) - 1 else ""
        if number == 0 and videos:
            record["embed"] = await _video(session, videos[0], job)
        elif number == 0 and job.files:
            record["embed"] = await _images(session, job.files)
        elif own or links:
            address = own or links[0][2]
            card = {"uri": address, "title": _short(address), "description": ""} if own else None
            try:
                card = await _card(session, address)
            except NO_PAGE as error:
                warnings.append(f"The link has no preview: {str(error) or type(error).__name__}.")
            if card:
                record["embed"] = {"$type": "app.bsky.embed.external", "external": card}
        records.append(record)
    return records


async def publish(job: Job) -> Result:
    parts, link = final_parts(job.text, job.link, bool(job.files))
    if longest(parts) > LIMIT:
        raise Rejected(f"{'with the link ' if text_length(job.text) <= LIMIT else ''}the text is too long for Bluesky")
    if len(job.files) > 1 and any(file.kind == "video" for file in job.files):
        raise Rejected("a post on Bluesky takes either images or one video")
    warnings: list[str] = []
    posts: list[dict] = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300, write=300)) as client:
        session = await _login(client, job.secrets)
        records = await _records(session, job, parts, link, warnings)
        job.commit(warnings)
        for number, record in enumerate(records):
            if posts:
                record["reply"] = {"root": posts[0], "parent": posts[-1]}
            try:
                answer = await _create(session, record)
            except (DriverError, RuntimeError) as error:
                if number:
                    warnings.append(f"Only the first {number} of {len(records)} parts are online for certain ({error}).")
                    break
                if isinstance(error, DriverError) and not isinstance(error, Rejected):
                    job.uncommit()
                raise
            posts.append({"uri": answer["uri"], "cid": answer["cid"]})
    who = session.handle if session.handle not in ("", "handle.invalid") else session.did
    return Result(f"https://bsky.app/profile/{who}/post/{posts[0]['uri'].rsplit('/', 1)[-1]}", warnings)


DRIVER = Driver(PLATFORM, publish, verify)
