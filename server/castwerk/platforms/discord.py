"""Discord through a channel webhook: free, official, no app registration."""

from __future__ import annotations

import json
import re
from contextlib import ExitStack

import httpx

from ..media import MB, MediaRule
from .base import Driver, DriverError, File, Job, NeedsLogin, Option, Platform, PostType, Rejected, Result, answers, answers_of, left_out

WEBHOOK = re.compile(r"^https://(?:\w+\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/(\d+)/([\w-]+)$")
TEXT_LIMIT = 2000
ALT = 1024
FILE_MB = 20  # per file, also on a server without boosts (10 until September 2026)
QUESTION, ANSWERS, ANSWER = 300, 10, 55  # of a poll
HOURS = (("1", "1 hour"), ("4", "4 hours"), ("8", "8 hours"), ("24", "1 day"), ("72", "3 days"), ("168", "1 week"), ("336", "2 weeks"), ("768", "32 days"))
REQUEST_LIMIT = 24 * MB  # all files of one request together: Discord takes 25 MiB, with the text and the headers


def final_text(text: str, link: str) -> str:
    """The message as it is sent: the link follows the text unless the text already has it."""
    return f"{text}\n{left_out(text, link)}".strip()


def measure(post_type: str, text: str, link: str, _options: dict) -> int:
    return len(text.strip() if post_type == "poll" else final_text(text, link))  # the link stands above the question


PLATFORM = Platform(
    key="discord",
    name="Discord",
    color="#5865f2",
    method="token",
    risk="low",
    risk_note="Official and free webhook of your own server.",
    credentials=(Option("webhook", "Webhook address", required=True, help="Looks like https://discord.com/api/webhooks/…"),),
    setup_help="Channel settings → Integrations → Webhooks → New webhook → Copy webhook URL.",
    daily_limit=50,
    min_gap_minutes=0,
    measure=measure,
    types=(
        PostType(
            key="message",
            label="Message",
            rule=MediaRule(max_count=10, image_mb=FILE_MB, video_mb=FILE_MB, image_format="keep"),
            max_text=TEXT_LIMIT,
            alt_text="all",
            max_alt=ALT,
            options=(
                Option("everyone", "Notify @everyone", kind="switch", default=False, help="Only works if the text contains @everyone."),
                Option("thread", "Title for a forum channel", max_length=100, help="Needed when the channel is a forum."),
            ),
        ),
        PostType(
            key="poll",
            label="Poll",
            rule=MediaRule(max_count=0),
            max_text=QUESTION,
            needs_text=True,
            alt_text="",
            note="The text is the question.",
            options=(
                answers_of(ANSWERS, ANSWER, least=1),
                Option("duration", "Open for", kind="select", default="24", choices=HOURS),
                Option("multiple", "Several answers per person", kind="switch", default=False),
                Option("thread", "Title for a forum channel", max_length=100, help="Needed when the channel is a forum."),
            ),
        ),
    ),
)


def _address(secrets: dict) -> str:
    found = WEBHOOK.match(secrets.get("webhook", "").strip())
    if not found:
        raise NeedsLogin("this is not a Discord webhook address")
    return f"https://discord.com/api/v10/webhooks/{found[1]}/{found[2]}"


async def _webhook(client: httpx.AsyncClient, address: str) -> dict:
    try:
        reply = await client.get(address)
    except httpx.HTTPError as error:
        raise DriverError("Discord cannot be reached") from error
    if reply.status_code in (401, 404):
        raise NeedsLogin("this webhook does not exist any more")
    if not reply.is_success:
        raise DriverError(f"Discord answered with {reply.status_code}")
    return reply.json()


async def verify(secrets: dict, _options: dict) -> str:
    async with httpx.AsyncClient(timeout=20) as client:
        return (await _webhook(client, _address(secrets))).get("name") or "webhook"


def _batches(job: Job) -> list[list[File]]:
    batches, size = [[]], 0
    for file in job.files:
        weight = file.path.stat().st_size
        if batches[-1] and size + weight > REQUEST_LIMIT:
            batches.append([])
            size = 0
        batches[-1].append(file)
        size += weight
    return batches


def _reason(errors: object) -> str:
    """The first sentence in the tree of errors. Above it, Discord only says “Invalid Form Body”."""
    if isinstance(errors, dict):
        for name, part in errors.items():
            if name == "_errors" and part:
                return str(part[0].get("message") or "")
            if found := _reason(part):
                return found
    return ""


async def _send(client: httpx.AsyncClient, address: str, params: dict, message: dict, files: list[File]) -> dict:
    """Return the message. DriverError: it certainly does not exist. RuntimeError: nobody knows."""
    if "poll" not in message:
        message["attachments"] = [{"id": number, "description": file.alt[:ALT]} for number, file in enumerate(files)]
    with ExitStack() as stack:
        uploads = {f"files[{number}]": (file.path.name, stack.enter_context(file.path.open("rb"))) for number, file in enumerate(files)}
        body = {"data": {"payload_json": json.dumps(message)}, "files": uploads} if files else {"json": message}
        try:
            reply = await client.post(address, params={"wait": "true", **params}, **body)
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise DriverError("Discord cannot be reached") from error
        except httpx.HTTPError as error:
            raise RuntimeError("Discord did not answer, so the message may be online") from error
    try:
        answer = reply.json()
    except ValueError:
        answer = {}
    code = reply.status_code
    if reply.is_success and answer.get("id"):
        if "poll" in message and not answer.get("poll"):
            raise RuntimeError("Discord took the message, but does not mention the poll")
        return answer
    if code in (401, 404):
        raise NeedsLogin("this webhook does not exist any more")
    if code == 429:
        raise DriverError("Discord wants a break, there were too many messages")
    if code == 413:
        raise Rejected("the files are too big for this Discord server")
    if 400 <= code < 500:
        raise Rejected(f"Discord refused the message: {_reason(answer.get('errors')) or answer.get('message') or code}")
    raise RuntimeError(f"Discord answered with {code}, so the message may be online")


def _poll(job: Job) -> dict:
    question, given = job.text.strip(), answers(job.options)
    if not question or len(question) > QUESTION or not 1 <= len(given) <= ANSWERS or max(map(len, given)) > ANSWER:
        raise Rejected(f"a poll on Discord takes a question of {QUESTION} characters and {ANSWERS} answers of {ANSWER}")
    return {"poll": {
        "question": {"text": question}, "answers": [{"poll_media": {"text": answer}} for answer in given],
        "duration": int(job.option("duration", "24")), "allow_multiselect": bool(job.option("multiple", False)),
    }}


async def publish(job: Job) -> Result:
    address = _address(job.secrets)
    poll = _poll(job) if job.post_type == "poll" else {}
    text = left_out(job.text, job.link) if poll else final_text(job.text, job.link)
    if len(text) > TEXT_LIMIT:
        raise Rejected(f"the text is too long for Discord (limit {TEXT_LIMIT}, the link counts too)")
    thread = " ".join(str(job.option("thread")).split())
    batches, first, warnings = _batches(job), {}, []
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300, write=300)) as client:
        server = (await _webhook(client, address)).get("guild_id")
        job.commit()
        for number, files in enumerate(batches):
            message = {"content": "" if number else text, "allowed_mentions": {"parse": ["everyone"] if job.option("everyone", False) else []}}
            message |= poll
            if thread and not number:
                message["thread_name"] = thread
            # The title creates a post in the forum. Everything that follows belongs into this post.
            params = {"thread_id": first["channel_id"]} if thread and number else {}
            try:
                answer = await _send(client, address, params, message, files)
            except (DriverError, RuntimeError) as error:
                if number:
                    warnings.append(f"Only the first {number} of {len(batches)} messages were sent for certain ({error}).")
                    break
                if isinstance(error, DriverError) and not isinstance(error, Rejected):
                    job.uncommit()  # a clear answer, or no connection: this message does not exist
                raise
            first = first or answer
    # Only the webhook knows the server, a message does not name it.
    return Result(f"https://discord.com/channels/{server}/{first['channel_id']}/{first['id']}" if server else "", warnings)


DRIVER = Driver(PLATFORM, publish, verify)
