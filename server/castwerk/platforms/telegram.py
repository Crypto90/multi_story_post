"""Telegram through a bot of the user: free, official, no app registration."""

from __future__ import annotations

import json
import logging
import re
from contextlib import ExitStack

import httpx

from ..media import MB, MediaError, MediaRule, probe
from ._page import length
from .base import Driver, DriverError, File, Job, NeedsLogin, Option, Platform, PostType, Rejected, Result, answers, answers_of, left_out
from .discord import final_text

API = "https://api.telegram.org"
TOKEN = re.compile(r"^\d+:[\w-]{20,}$")
TEXT_LIMIT, CAPTION_LIMIT = 4096, 1024
QUESTION, ANSWERS, ANSWER, BELOW = 300, 12, 100, 1024  # of a poll, the last one is the text below the question
SECONDS = (("", "No end"), ("3600", "1 hour"), ("21600", "6 hours"), ("86400", "1 day"), ("259200", "3 days"), ("604800", "1 week"), ("2592000", "30 days"))
REQUEST_LIMIT = 49 * MB  # Telegram takes 50 MB per upload, the rest is overhead
# In all three cases Telegram never got the whole request, so it cannot have acted on it.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.WriteTimeout)
NO_RIGHTS = re.compile(r"chat not found|not enough rights|no rights|administrator rights|not a member|kicked|blocked|WRITE_FORBIDDEN|ADMIN_REQUIRED", re.I)


def topic_number(value: object) -> int:
    """Accept what people paste: 17, #17, the link of the topic or that of a message in it. 0 when there is no number."""
    value = str(value).strip()
    found = re.search(r"[?&]thread=(\d+)", value) or re.search(r"\.me/(?:c/\d+|(?!c/)\w+)/(\d+)", value, re.I)
    found = found or (None if ".me/" in value.lower() else re.search(r"(\d+)\D*$", value))
    return int(found[1]) if found else 0


def problems(post_type: str, text: str, link: str, options: dict) -> list[str]:
    topic, found = str(options.get("topic") or "").strip(), []
    if topic and not topic_number(topic):
        found.append(f"“{topic}” in the settings of the account holds no number of a topic, copy the link of the topic")
    if post_type == "poll" and (over := length(_below(text, link, options)) - BELOW) > 0:
        found.append(f"the text below the question, with the link, is {over} characters too long (limit {BELOW})")
    return found


def _below(text: str, link: str, options: dict) -> str:
    return final_text(str(options.get("below") or ""), left_out(text, link))


def measure(post_type: str, text: str, link: str, _options: dict) -> int:
    return length(text.strip() if post_type == "poll" else final_text(text, link))


PLATFORM = Platform(
    key="telegram",
    name="Telegram",
    color="#229ed9",
    method="token",
    risk="low",
    risk_note="Official and free bot interface. Telegram allows bots to post in your own channels and groups.",
    credentials=(
        Option("token", "Bot token", required=True, help="From @BotFather, looks like 123456789:AAE…"),
        Option("chat", "Channel or group", required=True, help="@name of the channel, a link to one of its posts, or its number such as -1001234567890."),
    ),
    account_options=(Option("topic", "Topic", help="Only for groups with topics: the link of the topic, or the last number in it."),),
    setup_help=(
        "Write /newbot to @BotFather in Telegram and copy the token. Then add the bot to your channel as an administrator"
        " who may post messages. Private channel: copy the link of any post in it and paste that as the channel."
    ),
    daily_limit=30,
    min_gap_minutes=1,
    text_length=length,
    measure=measure,
    problems=problems,
    types=(
        PostType(
            key="message",
            label="Message",
            # Width plus height must stay below 10000 pixels: 1920 wide at 1:4 is 9600.
            rule=MediaRule(max_count=10, image_mb=9.5, video_mb=48, min_aspect=0.25, max_aspect=20),
            max_text=TEXT_LIMIT,
            alt_text="",
            note="A text above 1024 characters follows the pictures as its own message.",
            options=(
                Option("silent", "Send without a sound", kind="switch", default=False),
                Option("no_preview", "No preview for links", kind="switch", default=False),
            ),
        ),
        PostType(
            key="poll",
            label="Poll",
            rule=MediaRule(max_count=1, image_mb=9.5, video_mb=48, min_aspect=0.25, max_aspect=20),
            max_text=QUESTION,
            needs_text=True,
            alt_text="",
            note="The text is the question. The link goes below it.",
            options=(
                answers_of(ANSWERS, ANSWER, least=1),
                Option("below", "Text below the question", kind="textarea", max_length=BELOW),
                Option("duration", "Open for", kind="select", choices=SECONDS),
                Option("multiple", "Several answers per person", kind="switch", default=False),
                Option("silent", "Send without a sound", kind="switch", default=False),
            ),
        ),
    ),
)


class _HideToken(logging.Filter):
    """httpx logs every address it calls, and the address of a bot contains its token."""

    def filter(self, record: logging.LogRecord) -> bool:
        return API not in record.getMessage()


logging.getLogger("httpx").addFilter(_HideToken())


def _credentials(secrets: dict) -> tuple[str, str]:
    token = secrets.get("token", "").strip()
    if not TOKEN.match(token):
        raise NeedsLogin("this is not a bot token, copy it again from @BotFather")
    chat = re.sub(r"^(https?://)?(t|telegram)\.me/(s/)?", "@", secrets.get("chat", "").strip(), flags=re.I)
    if found := re.match(r"@c/(\d+)", chat):  # link to a post in a private channel
        return token, f"-100{found[1]}"
    if found := re.match(r"@?([a-z]\w{3,})(?:[/?]|$)", chat, re.I):
        return token, f"@{found[1]}"
    if re.fullmatch(r"-?\d+", chat):
        return token, chat
    raise NeedsLogin("this is not the name, link or number of a channel. Invite links do not work here")


async def _call(client: httpx.AsyncClient, token: str, method: str, payload: dict | None = None, files: dict | None = None):
    """Return the answer. DriverError: certainly nothing happened. RuntimeError: nobody knows.

    The address contains the token and the exceptions of httpx know the address, so they stop here.
    """
    body = {"data": payload, "files": files} if files else {"json": payload or {}}
    try:
        reply = await client.post(f"{API}/bot{token}/{method}", **body)
    except NOT_SENT:
        raise DriverError("Telegram cannot be reached") from None
    except httpx.HTTPError as error:
        raise RuntimeError(f"Telegram did not answer ({type(error).__name__})") from None
    try:
        answer = reply.json()
    except ValueError:
        answer = {}
    if reply.is_success and answer.get("ok"):
        return answer["result"]
    code, why, more = reply.status_code, answer.get("description", ""), answer.get("parameters") or {}
    if code in (401, 404):
        raise NeedsLogin("Telegram does not accept this bot token (any more)")
    if "migrate_to_chat_id" in more:
        raise NeedsLogin(f"this group got a new number from Telegram: {more['migrate_to_chat_id']}", hint="Enter the new number in the account.")
    if code == 403 or NO_RIGHTS.search(why):
        raise NeedsLogin(f"the bot may not post there: {why or code}", hint="Add the bot to the channel as an administrator who may post messages.")
    if code == 429:
        raise DriverError(f"Telegram wants a break of {more.get('retry_after', 'a few')} seconds")
    if code == 413:
        raise Rejected("the files are too big for Telegram")
    if 400 <= code < 500:
        raise Rejected(f"Telegram refused the message: {why or code}")
    raise RuntimeError(f"Telegram answered with {code}")


async def verify(secrets: dict, _options: dict) -> str:
    token, chat = _credentials(secrets)
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            bot = await _call(client, token, "getMe")
            place = await _call(client, token, "getChat", {"chat_id": chat})
            if place["type"] != "private":
                member = await _call(client, token, "getChatMember", {"chat_id": chat, "user_id": bot["id"]})
                in_channel = place["type"] == "channel"
                allowed = member["status"] == "administrator" and member.get("can_post_messages") if in_channel else (
                    member["status"] in ("administrator", "member") or member.get("can_send_messages")
                )
                if not allowed:
                    raise NeedsLogin(f"make @{bot.get('username')} an administrator who may post messages" if in_channel else f"add @{bot.get('username')} to the group")
    except RuntimeError as error:
        raise DriverError(str(error)) from None
    return f"@{place['username']}" if place.get("username") else place.get("title") or place.get("first_name") or chat


def _plan(job: Job) -> list[tuple[list[File], str]]:
    """The messages to send: albums that fit into one upload, and the text where there is room for it."""
    text = final_text(job.text, job.link)
    if length(text) > TEXT_LIMIT:
        raise Rejected(f"the text is too long for Telegram (limit {TEXT_LIMIT}, the link counts too)")
    batches, size = [], 0
    for file in job.files:
        weight = file.path.stat().st_size
        if not batches or size + weight > REQUEST_LIMIT:
            batches.append([])
            size = 0
        batches[-1].append(file)
        size += weight
    if not batches or length(text) > CAPTION_LIMIT:
        return [*((batch, "") for batch in batches), ([], text)]
    return [(batch, "" if number else text) for number, batch in enumerate(batches)]


async def _message(files: list[File], text: str, preview: dict) -> tuple[str, dict, list[File]]:
    """One message the way Telegram wants it: the method, its fields and the files."""
    if not files:
        return "sendMessage", {"text": text, "link_preview_options": preview}, []
    items = []
    for number, file in enumerate(files):
        item = {"type": "video" if file.kind == "video" else "photo", "media": f"attach://file{number}"}
        if file.kind == "video":
            item["supports_streaming"] = True
            try:  # without its size a vertical video shows up as a square on some phones
                info = await probe(file.path)
                item |= {"width": info["width"], "height": info["height"], "duration": round(info["duration"])}
            except MediaError:
                pass
        items.append(item)
    if text:
        items[0]["caption"] = text
    if len(items) > 1:
        return "sendMediaGroup", {"media": json.dumps(items)}, files
    kind, media = items[0].pop("type"), items[0].pop("media")
    return f"send{kind.title()}", {**items[0], kind: media}, files


async def _poll(job: Job) -> tuple[str, dict, list[File]]:
    question, given, below = job.text.strip(), answers(job.options), _below(job.text, job.link, job.options)
    if not question or length(question) > QUESTION or not 1 <= len(given) <= ANSWERS or max(map(length, given)) > ANSWER:
        raise Rejected(f"a poll on Telegram takes a question of {QUESTION} characters and {ANSWERS} answers of {ANSWER}")
    fields: dict = {"question": question, "options": [{"text": answer} for answer in given], "allows_multiple_answers": bool(job.option("multiple", False))}
    if below:
        fields["description"] = below
    if job.option("duration"):
        fields["open_period"] = int(job.option("duration"))
    if job.files:  # an upload is a form, and there these two have to be texts
        fields["media"] = json.dumps({"type": "video" if job.files[0].kind == "video" else "photo", "media": "attach://file0"})
        fields["options"] = json.dumps(fields["options"])
    return "sendPoll", fields, job.files


async def _send(client: httpx.AsyncClient, token: str, method: str, fields: dict, files: list[File]) -> dict:
    with ExitStack() as stack:
        uploads = {f"file{number}": (file.path.name, stack.enter_context(file.path.open("rb"))) for number, file in enumerate(files)}
        answer = await _call(client, token, method, fields, uploads)
    return answer[0] if isinstance(answer, list) else answer  # an album is a list of messages


async def publish(job: Job) -> Result:
    token, chat = _credentials(job.secrets)
    for problem in problems(job.post_type, job.text, job.link, job.options):
        raise Rejected(problem)
    common = {"chat_id": chat, "disable_notification": bool(job.option("silent", False))}
    if (topic := topic_number(job.option("topic"))) > 1:  # 1 is the topic “General”, and Telegram refuses this number
        common["message_thread_id"] = topic
    preview = {"is_disabled": True} if job.option("no_preview", False) else {"url": job.link} if job.link else {}
    messages = [await _poll(job)] if job.post_type == "poll" else [await _message(files, text, preview) for files, text in _plan(job)]
    first: dict = {}
    warnings: list[str] = []
    job.commit()
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300, write=300)) as client:
        for number, (method, fields, files) in enumerate(messages):
            try:
                message = await _send(client, token, method, {**common, **fields}, files)
            except (DriverError, RuntimeError) as error:
                if number:
                    warnings.append(f"Only the first {number} of {len(messages)} messages were sent for certain ({error}).")
                    break
                if isinstance(error, DriverError) and not isinstance(error, Rejected):
                    job.uncommit()  # a clear answer, or no connection: this message does not exist
                raise
            if method == "sendPoll" and not message.get("poll"):
                warnings.append("The message is online, but Telegram does not mention the poll.")
            first = first or message
    return Result(_link(first), warnings)


def _link(message: dict) -> str:
    chat, number = message.get("chat", {}), message.get("message_id")
    if chat.get("username") and chat.get("type") != "private":
        return f"https://t.me/{chat['username']}/{number}"
    inner = str(chat.get("id", ""))
    return f"https://t.me/c/{inner[4:]}/{number}" if inner.startswith("-100") else ""


DRIVER = Driver(PLATFORM, publish, verify)
